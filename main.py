import sys

from rex_workspace.app import run


if __name__ == "__main__":
    raise SystemExit(run(smoke_test="--smoke-test" in sys.argv[1:]))

