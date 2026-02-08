"""Coder agent entry point."""

from .worker import CoderWorker


def main() -> None:
    agent = CoderWorker()
    agent.start()


if __name__ == "__main__":
    main()
