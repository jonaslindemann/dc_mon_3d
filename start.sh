#!/usr/bin/env sh
# Start the data center monitor.
#   ./start.sh                         the sample data center
#   ./start.sh path/to/inventory.json  another inventory
#   ./start.sh --help                  all options
#
# Python is chosen in this order:
#   1. DCMON_PYTHON, the path of a python executable
#   2. the conda environment DCMON_ENV (default ivf2-env) under miniconda3 or anaconda3
#   3. python3 on the PATH
cd "$(dirname "$0")" || exit 1

env_name="${DCMON_ENV:-ivf2-env}"
py="${DCMON_PYTHON:-}"
if [ -z "$py" ]; then
    for base in "$HOME/miniconda3" "$HOME/anaconda3" "$HOME/miniforge3" /opt/conda; do
        if [ -x "$base/envs/$env_name/bin/python" ]; then
            py="$base/envs/$env_name/bin/python"
            break
        fi
    done
fi
py="${py:-python3}"

if ! "$py" -c "import ivf2, pydantic" >/dev/null 2>&1; then
    echo "Could not import ivf2 and pydantic with '$py'." >&2
    echo "Set DCMON_PYTHON to a python that has them, or DCMON_ENV to the conda environment name." >&2
    exit 1
fi

exec "$py" -m dcviz "$@"
