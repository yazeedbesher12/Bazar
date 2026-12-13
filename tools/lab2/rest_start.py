"""Start a configured REST deployment and explicitly establish Frontend readiness."""

import argparse
import json
import subprocess
import time

import requests


def compose_args(project, env_file, benchmark):
    args = ["docker", "compose", "--env-file", str(env_file), "-p", project, "-f", "compose.rest.yaml"]
    if benchmark:
        args += ["-f", "compose.rest.benchmark.yaml"]
    return args


def run(args):
    return subprocess.check_output(args, text=True).strip()


def configuration(args):
    config = json.loads(run(args + ["config", "--format", "json"]))
    expected = {"frontend", "catalog-primary", "catalog-secondary", "order-primary", "order-secondary"}
    if "frontend-disabled" in config["services"]:
        expected.add("frontend-disabled")
    if set(config["services"]) != expected:
        raise ValueError("Unexpected REST service topology")
    mounts = []
    for name, service in config["services"].items():
        volumes = service.get("volumes", [])
        if len(volumes) != 1 or volumes[0]["type"] != "volume" or volumes[0]["target"] != "/data":
            raise ValueError("Each REST service requires exactly one exclusive data volume")
        mounts.append(volumes[0]["source"])
    if len(set(mounts)) != len(mounts):
        raise ValueError("REST services must not share a database volume")
    env = config["services"]["catalog-primary"]["environment"]
    tokens = (env["CATALOG_REPLICATION_TOKEN"], env["FRONTEND_RECOVERY_TOKEN"],
              config["services"]["order-primary"]["environment"]["ORDER_REPLICATION_TOKEN"])
    if min(map(len, tokens)) < 32 or len(set(tokens)) != 3:
        raise ValueError("Use three distinct private tokens of at least 32 characters")
    return config


def urls(args, config):
    return {name: "http://" + run(args + ["port", name, str(
        5000 if name.startswith("frontend") else 5001 if name.startswith("catalog") else 5002)])
            for name in config["services"]}


def wait_health(url):
    for _ in range(60):
        try:
            if requests.get(url + "/health", timeout=(1, 1)).status_code == 200:
                return
        except requests.RequestException:
            pass
        time.sleep(.5)
    raise RuntimeError("Health readiness timed out for " + url)


def register(url, token):
    ready = requests.get(url + "/ready", timeout=(1, 3))
    if ready.status_code == 200:
        return
    # Info admission must already be blocked while callbacks and health are live.
    blocked = requests.get(url + "/info/1", timeout=(1, 3))
    if blocked.status_code != 503 or blocked.json()["error"]["code"] != "consistency_unavailable":
        raise RuntimeError("Frontend served a protected read before admission")
    for _ in range(8):
        response = requests.post(url + "/internal/frontend/recovery/register",
                                 headers={"X-Frontend-Token": token}, timeout=(2, 35),
                                 allow_redirects=False)
        if response.status_code == 200:
            if requests.get(url + "/ready", timeout=(1, 3)).status_code == 200:
                return
        time.sleep(.5)
    raise RuntimeError("Frontend recovery remains blocked; inspect journals and invalidations")


def verify_orders(locations, config):
    snapshots = []
    for name in ("order-primary", "order-secondary"):
        env = config["services"][name]["environment"]
        response = requests.get(locations[name] + "/internal/order/snapshot",
                                headers={"X-Order-Token": env["ORDER_REPLICATION_TOKEN"]},
                                timeout=(2, 5), allow_redirects=False)
        if response.status_code != 200:
            raise RuntimeError("Order readiness evidence unavailable")
        snapshot = response.json()
        expected = dict(node=env["ORDER_REPLICA_ID"], peer_id=env["ORDER_PEER_ID"],
                        role=env["ORDER_REPLICA_ROLE"], url=env["ORDER_SELF_URL"],
                        peer=env["ORDER_PEER_URL"], epoch=env["ORDER_REPLICATION_EPOCH"])
        if snapshot.get("identity") != expected:
            raise RuntimeError("Order identity disagrees with the configured deployment")
        snapshots.append(snapshot)
    if (snapshots[0]["events"] != snapshots[1]["events"]
            or snapshots[0]["attempts"] != snapshots[1]["attempts"]):
        raise RuntimeError("Order ledgers require explicit reconciliation before startup admission")


def start(args, config, build=False):
    backends = ["catalog-primary", "catalog-secondary", "order-primary", "order-secondary"]
    fronts = [s for s in config["services"] if s.startswith("frontend")]
    if build:
        subprocess.run(args + ["build"], check=True)
    subprocess.run(args + ["up", "-d", *backends], check=True)
    subprocess.run(args + ["up", "-d", *fronts], check=True)
    locations = urls(args, config)
    for url in locations.values():
        wait_health(url)
    verify_orders(locations, config)
    for name in fronts:
        register(locations[name], config["services"][name]["environment"]["FRONTEND_RECOVERY_TOKEN"])
    return locations


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--env-file", required=True)
    parser.add_argument("--benchmark", action="store_true")
    parser.add_argument("--build", action="store_true")
    options = parser.parse_args()
    args = compose_args(options.project, options.env_file, options.benchmark)
    config = configuration(args)
    print(json.dumps(start(args, config, options.build), indent=2))


if __name__ == "__main__":
    main()
