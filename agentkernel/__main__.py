import argparse

import uvicorn


def main():
    parser = argparse.ArgumentParser(description="AgentKernel local API")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--container-local",
        action="store_true",
        help="Allow container-internal bind; publish only to loopback",
    )
    args = parser.parse_args()
    if args.host not in {"127.0.0.1", "localhost"} and not (
        args.container_local and args.host == "0.0.0.0"
    ):
        parser.error(
            "Only loopback binding is supported; container binding requires --container-local"
        )
    uvicorn.run("agentkernel.api:app", host=args.host, port=args.port, proxy_headers=False)


if __name__ == "__main__":
    main()
