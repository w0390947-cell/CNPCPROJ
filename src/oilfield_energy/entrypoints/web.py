"""Launch the local unified simulation HTTP service."""

import argparse

import uvicorn

from ..bootstrap.web_application import app


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the unified local simulation Web API")
    parser.parse_args()
    uvicorn.run(app, host="127.0.0.1", port=8000, reload=False)


if __name__ == "__main__":
    main()
