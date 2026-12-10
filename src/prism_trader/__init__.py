"""prism-trader：美股和港股量化研究系统，底座是 NautilusTrader。"""


def main() -> None:
    import sys

    from prism_trader.cli import main as cli_main

    sys.exit(cli_main())
