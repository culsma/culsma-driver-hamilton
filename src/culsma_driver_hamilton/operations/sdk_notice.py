"""License notice carried by exported methods that embed SDK records."""
from importlib.resources import files


def sdk_notice():
    text = files('culsma_driver_hamilton.instruments.pipetting').joinpath('sdk/LICENSE.txt').read_text()
    return ['// ' + line for line in text.splitlines()]
