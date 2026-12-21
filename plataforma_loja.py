import os
from pathlib import Path


def pasta_dados():
    if os.name == "nt":
        return Path(os.environ["LOCALAPPDATA"]) / "OverSystem" / "Loja" / "dados"
    return Path(__file__).resolve().parent / "dados"
