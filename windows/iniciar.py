"""Ponto de entrada do atalho da loja no Windows."""
import ctypes
import sys


if __name__ == "__main__":
    try:
        import loja
        if len(sys.argv) == 1:
            sys.argv.append("--abrir")
        loja.main()
    except (OSError, ValueError, SystemExit) as error:
        if isinstance(error, SystemExit) and not error.code:
            raise
        ctypes.windll.user32.MessageBoxW(None, f"Confira a janela da loja.\n{error}", "Sistema da loja", 16)
        raise
