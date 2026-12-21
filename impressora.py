import errno
import os
import select
import stat
import struct
from pathlib import Path
from threading import Lock
from time import monotonic
from unicodedata import category

from identidade import COMPLEMENTO_LOJA, NOME_LOJA


PORTA = Path("/dev/usb/lp0")
PONTOS_POR_MM = 8
LARGURA_IMPRIMIVEL_MM = 48
MARGEM = 2 * PONTOS_POR_MM
TRAVA = Lock()


class ErroImpressao(Exception):
    def __init__(self, message, status=503):
        super().__init__(message)
        self.status = status


def linhas_ajustadas(texto, fonte, largura):
    for paragrafo in texto.split("\n"):
        # Remove controles invisíveis e preserva quebras de linha da recepção.
        palavras = "".join(c for c in paragrafo if category(c) != "Cc" or c == "\t").split()
        linha = ""
        for palavra in palavras:
            tentativa = f"{linha} {palavra}" if linha else palavra
            if fonte.getlength(tentativa) <= largura:
                linha = tentativa
                continue
            if linha:
                yield linha
                linha = ""
            for letra in palavra:
                if linha and fonte.getlength(linha + letra) > largura:
                    yield linha
                    linha = ""
                linha += letra
        yield linha


def raster_etiqueta(ordem, largura_mm, altura_mm, numero):
    largura = min(largura_mm, LARGURA_IMPRIMIVEL_MM) * PONTOS_POR_MM
    try:
        from PIL import Image, ImageDraw, ImageFont

        regular, bold = ("arial.ttf", "arialbd.ttf") if os.name == "nt" else ("DejaVuSans.ttf", "DejaVuSans-Bold.ttf")
        fonte = ImageFont.truetype(regular, 25)
        tamanho_marca = 23 if largura_mm < 28 else 26
        marca = ImageFont.truetype(bold, tamanho_marca)
        subtitulo = ImageFont.truetype(bold, 17)
    except (ImportError, OSError):
        raise ErroImpressao(
            "Para imprimir pelo USB, instale Pillow e a fonte DejaVu Sans. Consulte o guia."
        ) from None

    telefone = numero == "phone"
    if telefone and not ordem["phone"]:
        raise ErroImpressao("Esta entrada não tem telefone cadastrado.", 400)
    altura = altura_mm * PONTOS_POR_MM
    imagem = Image.new("L", (largura, altura), 255)
    desenho = ImageDraw.Draw(imagem)
    data = "/".join(reversed(ordem["received_on"].split("-")))
    campos = (
        f"Nome {ordem['customer']}",
        f"Telefone {ordem['phone']}" if telefone else f"OS {ordem['id']:05d}",
        f"Data {data}",
        f"Obs. {ordem['condition_notes'] or '—'}",
    )
    y = MARGEM
    desenho.line((MARGEM, y, largura - MARGEM, y), fill=0, width=3)
    y += 10
    deslocamento = round(marca.getlength(NOME_LOJA)) + 7
    desenho.text((MARGEM, y), NOME_LOJA, font=marca, fill=0, anchor="lt")
    if deslocamento + subtitulo.getlength(COMPLEMENTO_LOJA) <= largura - 2 * MARGEM:
        desenho.text((MARGEM + deslocamento, y + 7), COMPLEMENTO_LOJA, font=subtitulo, fill=0, anchor="lt")
        y += 31
    else:
        y += 28
        desenho.text((MARGEM, y), COMPLEMENTO_LOJA, font=subtitulo, fill=0, anchor="lt")
        y += 23
    for campo in campos:
        for linha in linhas_ajustadas(campo, fonte, largura - 2 * MARGEM):
            if y + 30 > altura - MARGEM:
                raise ErroImpressao("O conteúdo não cabe nessa etiqueta. Confira a altura do papel.", 400)
            desenho.text((MARGEM, y), linha, font=fonte, fill=0, anchor="lt")
            y += 30
        y += 4
    return imagem


def comandos_escpos(imagem):
    # No ESC/POS, um bit 1 marca um ponto preto. No Pillow, o preto vale 0.
    pontos = imagem.point(lambda pixel: 255 if pixel < 180 else 0, "1").tobytes()
    bytes_por_linha = imagem.width // 8
    comandos = bytearray(b"\x1b\x40")
    # Cabeçalhos de até 255 linhas também servem em firmwares ESC/POS mais antigos.
    for inicio in range(0, imagem.height, 255):
        linhas = min(255, imagem.height - inicio)
        comandos += b"\x1d\x76\x30\x00" + struct.pack("<HH", bytes_por_linha, linhas)
        comandos += pontos[inicio * bytes_por_linha:(inicio + linhas) * bytes_por_linha]
    return comandos


def esperar_porta(poller, limite):
    restante = limite - monotonic()
    if restante <= 0:
        raise TimeoutError()
    eventos = poller.poll(restante * 1000)
    if not eventos:
        raise TimeoutError()
    if eventos[0][1] & (select.POLLERR | select.POLLHUP | select.POLLNVAL):
        raise OSError(errno.EIO, "Impressora desconectada ou indisponível")


def enviar_windows(comandos):
    import win32print
    fila = os.getenv("LOJA_IMPRESSORA_WINDOWS")
    if not fila:
        raise ErroImpressao("Informe a fila da impressora ESC/POS na variável LOJA_IMPRESSORA_WINDOWS.")
    handle = win32print.OpenPrinter(fila)
    try:
        win32print.StartDocPrinter(handle, 1, ("Etiqueta da loja", None, "RAW"))
        try:
            if win32print.WritePrinter(handle, bytes(comandos)) != len(comandos):
                raise ErroImpressao("A fila recebeu apenas parte da etiqueta.")
            win32print.EndDocPrinter(handle)
        except Exception:
            win32print.AbortPrinter(handle)
            raise
    finally:
        win32print.ClosePrinter(handle)


def enviar_usb(comandos):
    if not TRAVA.acquire(blocking=False):
        raise ErroImpressao("Já existe um envio para a impressora. Aguarde e tente novamente.", 409)
    try:
        if os.name == "nt":
            enviar_windows(comandos)
            return
        fd = os.open(PORTA, os.O_WRONLY | os.O_NONBLOCK | os.O_NOCTTY)
        try:
            if not stat.S_ISCHR(os.fstat(fd).st_mode):
                raise ErroImpressao(f"{PORTA} não é uma porta de impressora.")
            poller = select.poll()
            poller.register(fd, select.POLLOUT)
            limite = monotonic() + 12
            dados = memoryview(comandos)
            while dados:
                esperar_porta(poller, limite)
                try:
                    enviados = os.write(fd, dados)
                except BlockingIOError:
                    continue
                if enviados <= 0:
                    raise OSError(errno.EIO, "A impressora não recebeu dados")
                dados = dados[enviados:]
            # O usblp pode retornar antes da transferência do último bloco.
            esperar_porta(poller, limite)
        finally:
            os.close(fd)
    except FileNotFoundError:
        raise ErroImpressao(f"Impressora indisponível em {PORTA}. Confira a conexão USB.") from None
    except PermissionError:
        raise ErroImpressao(f"O usuário do sistema está sem permissão de escrita em {PORTA}.") from None
    except TimeoutError:
        raise ErroImpressao("A impressora demorou a responder. Confira o papel antes de reenviar.") from None
    except OSError as error:
        if error.errno == errno.EBUSY:
            raise ErroImpressao("A porta USB está em uso. Aguarde a outra impressão e tente novamente.", 409) from None
        raise ErroImpressao("Falha de comunicação USB. Confira a impressora e se a etiqueta saiu antes de reenviar.") from error
    finally:
        TRAVA.release()


def imprimir_etiqueta(ordem, largura_mm, altura_mm, numero):
    imagem = raster_etiqueta(ordem, largura_mm, altura_mm, numero)
    enviar_usb(comandos_escpos(imagem))
