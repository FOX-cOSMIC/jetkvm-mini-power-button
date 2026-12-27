"""Where everything lies. PB_WORK names another folder for downloads, builds and results."""
import glob
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WORK = os.environ.get('PB_WORK', f'{REPO}/.work')
RUN = f'{WORK}/run'
os.environ['PB_WORK'] = WORK  # for the shell scripts


def tool(pattern):
    found = sorted(glob.glob(f'{WORK}/idf-tools/tools/{pattern}'))
    if not found:
        sys.exit(f'{pattern} is missing in {WORK}: run simulation/setup.sh first')
    return found[-1]
