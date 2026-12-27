# source this: the work folder and ESP-IDF 6.0.2
[ -n "${PB_WORK:-}" ] || { echo "PB_WORK is not set" >&2; return 1; }
unset IDF_PATH IDF_PYTHON_ENV_PATH # of another ESP-IDF that is active in this terminal
export IDF_TOOLS_PATH="$PB_WORK/idf-tools"
. "$PB_WORK/idf/export.sh" > /dev/null
