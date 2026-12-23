"""Busca segura de CEP e resolução/validação offline de municípios do IBGE."""
from __future__ import annotations

import json
import re
import threading
import time
import unicodedata
from functools import lru_cache
from pathlib import Path

from fiscal import FiscalError

UF_CODES = dict(zip(
    "RO AC AM RR PA AP TO MA PI CE RN PB PE AL SE BA MG ES RJ SP PR SC RS MS MT GO DF".split(),
    "11 12 13 14 15 16 17 21 22 23 24 25 26 27 28 29 31 32 33 35 41 42 43 50 51 52 53".split(),
))

# Os 9 códigos oficiais do IBGE que não seguem a fórmula módulo 10 por legado histórico.
IBGE_DV_EXCECOES = frozenset({
    "2201919",  # Bom Princípio do Piauí / PI
    "2201988",  # Brejo do Piauí / PI
    "2202251",  # Canavieira / PI
    "2611533",  # Quixaba / PE
    "3117836",  # Cônego Marinho / MG
    "3152131",  # Ponto Chique / MG
    "4305871",  # Coronel Barros / RS
    "5203939",  # Buriti de Goiás / GO
    "5203962",  # Buritinópolis / GO
})

CEP_PATTERN = re.compile(r"^[0-9]{8}$")
IBGE_PATTERN = re.compile(r"^[0-9]{7}$")
TIMEOUT = (2.5, 3.5)
MAX_CEP_BYTES = 64 * 1024
CACHE_TTL_SECONDS = 24 * 60 * 60
CACHE_MAX_ITEMS = 512
RATE_LIMIT_MAX = 20
RATE_LIMIT_WINDOW_SECONDS = 60
MAX_CONCURRENT_PROVIDER_CALLS = 4
CIRCUIT_FAILURE_THRESHOLD = 3
CIRCUIT_OPEN_SECONDS = 30
MAX_UF_LEN = 2
MAX_MUNICIPIO_LEN = 100

_cache_lock = threading.Lock()
_cep_cache: dict[str, tuple[float, dict]] = {}
_rate_lock = threading.Lock()
_rate_windows: dict[str, list[float]] = {}
_inflight_lock = threading.Lock()
_inflight: dict[str, tuple[threading.Event, dict]] = {}
_provider_semaphore = threading.Semaphore(MAX_CONCURRENT_PROVIDER_CALLS)
_circuit_lock = threading.Lock()
_circuit_failures = 0
_circuit_open_until = 0.0


def normalizar_texto(valor: str) -> str:
    """Remove acentos, normaliza espaços e converte para minúsculas."""
    texto = unicodedata.normalize("NFKD", str(valor or ""))
    sem_acentos = "".join(ch for ch in texto if not unicodedata.combining(ch))
    return " ".join(sem_acentos.casefold().split())


def digito_verificador_ibge_valido(codigo: str) -> bool:
    """Valida o dígito verificador módulo 10 do código IBGE (com as 9 exceções oficiais)."""
    if not isinstance(codigo, str) or not IBGE_PATTERN.fullmatch(codigo):
        return False
    if codigo in IBGE_DV_EXCECOES:
        return True
    total = 0
    for indice, caractere in enumerate(codigo[:6]):
        produto = int(caractere) * (1 if indice % 2 == 0 else 2)
        total += produto // 10 + produto % 10
    esperado = (10 - total % 10) % 10
    return int(codigo[6]) == esperado


def validar_codigo_ibge(codigo: str, uf: str = "") -> str:
    """Valida 7 dígitos, compatibilidade com a UF e dígito verificador IBGE."""
    codigo = str(codigo or "").strip()
    if not IBGE_PATTERN.fullmatch(codigo):
        raise FiscalError("O código IBGE do município deve ter exatamente 7 dígitos numéricos.")
    if uf:
        sigla = str(uf).strip().upper()
        prefixo = UF_CODES.get(sigla)
        if not prefixo:
            raise FiscalError("Informe uma sigla de UF válida.")
        if codigo[:2] != prefixo:
            raise FiscalError(f"O código IBGE do município não corresponde à UF {sigla}.")
    if not digito_verificador_ibge_valido(codigo):
        raise FiscalError("O código IBGE do município tem dígito verificador inválido.")
    return codigo


def _caminho_catalogo_ibge() -> Path:
    local = Path(__file__).resolve().parent / "dados" / "municipios_ibge.csv"
    if local.is_file():
        return local
    import brazilfiscalreport
    return Path(brazilfiscalreport.__file__).resolve().parent / "danfse" / "municipios_ibge.csv"


@lru_cache(maxsize=1)
def _carregar_municipios() -> tuple[dict[str, tuple[str, str]], dict[tuple[str, str], tuple[str, str]]]:
    por_codigo: dict[str, tuple[str, str]] = {}
    por_uf_nome: dict[tuple[str, str], tuple[str, str]] = {}
    caminho = _caminho_catalogo_ibge()
    try:
        linhas = caminho.read_text(encoding="utf-8").splitlines()
    except OSError as error:
        raise FiscalError("Catálogo local de municípios do IBGE indisponível no servidor.", 503) from error
    for linha in linhas:
        linha = linha.strip()
        if not linha:
            continue
        partes = linha.split(";")
        if len(partes) != 3:
            continue
        codigo, nome, uf = (parte.strip() for parte in partes)
        uf = uf.upper()
        if not IBGE_PATTERN.fullmatch(codigo) or uf not in UF_CODES:
            continue
        por_codigo[codigo] = (nome, uf)
        por_uf_nome[(uf, normalizar_texto(nome))] = (codigo, nome)
    return por_codigo, por_uf_nome


def municipio_por_codigo(codigo: str) -> dict | None:
    """Retorna {ibge, municipio, uf} se o código constar no catálogo oficial."""
    codigo = str(codigo or "").strip()
    if not IBGE_PATTERN.fullmatch(codigo):
        return None
    por_codigo, _ = _carregar_municipios()
    achado = por_codigo.get(codigo)
    if not achado:
        return None
    nome, uf = achado
    return {"ibge": codigo, "municipio": nome, "uf": uf}


def resolver_municipio_ibge(uf: str, municipio: str) -> dict | None:
    """Resolve código IBGE offline por UF + nome do município (ignora acentos e caixa)."""
    if not isinstance(uf, str) or not isinstance(municipio, str):
        return None
    if len(uf) > MAX_UF_LEN or len(municipio) > MAX_MUNICIPIO_LEN:
        return None
    sigla = uf.strip().upper()
    chave = normalizar_texto(municipio)
    if sigla not in UF_CODES or not chave:
        return None
    _, por_uf_nome = _carregar_municipios()
    achado = por_uf_nome.get((sigla, chave))
    if not achado:
        return None
    codigo, nome_oficial = achado
    return {"ibge": codigo, "municipio": nome_oficial, "uf": sigla}


def limpar_cache_cep() -> None:
    """Limpa cache, rate limit, estado in-flight e circuit breaker (útil em testes)."""
    global _circuit_failures, _circuit_open_until
    with _cache_lock:
        _cep_cache.clear()
    with _rate_lock:
        _rate_windows.clear()
    with _inflight_lock:
        _inflight.clear()
    with _circuit_lock:
        _circuit_failures = 0
        _circuit_open_until = 0.0


def _verificar_rate_limit(actor: str) -> None:
    if not actor:
        return
    agora = time.monotonic()
    limite = agora - RATE_LIMIT_WINDOW_SECONDS
    with _rate_lock:
        if len(_rate_windows) > 256:
            expirados = [chave for chave, marcas in _rate_windows.items() if not marcas or marcas[-1] <= limite]
            for chave in expirados:
                _rate_windows.pop(chave, None)
        marcas = [t for t in _rate_windows.get(actor, ()) if t > limite]
        if len(marcas) >= RATE_LIMIT_MAX:
            _rate_windows[actor] = marcas
            raise FiscalError("Muitas consultas de CEP em sequência. Aguarde um minuto e tente novamente.", 429)
        marcas.append(agora)
        _rate_windows[actor] = marcas


def _verificar_circuit_breaker() -> None:
    agora = time.monotonic()
    with _circuit_lock:
        if _circuit_open_until > agora:
            raise FiscalError("Consulta de CEP temporariamente indisponível. Preencha o endereço manualmente.", 503)


def _registrar_sucesso_provedor() -> None:
    global _circuit_failures, _circuit_open_until
    with _circuit_lock:
        _circuit_failures = 0
        _circuit_open_until = 0.0


def _registrar_falha_provedor() -> None:
    global _circuit_failures, _circuit_open_until
    with _circuit_lock:
        _circuit_failures += 1
        if _circuit_failures >= CIRCUIT_FAILURE_THRESHOLD:
            _circuit_open_until = time.monotonic() + CIRCUIT_OPEN_SECONDS


def _campo_texto(valor, nome: str, limite: int) -> str:
    if valor is None:
        return ""
    if not isinstance(valor, str):
        raise FiscalError(f"Serviço de CEP retornou campo '{nome}' inválido.", 502)
    return valor.strip()[:limite]


def _ler_json_limitado(url: str) -> tuple[int, dict | None]:
    import requests

    with requests.get(
        url,
        timeout=TIMEOUT,
        allow_redirects=False,
        stream=True,
        headers={"Accept": "application/json"},
    ) as response:
        if response.status_code in (301, 302, 303, 307, 308):
            raise FiscalError("Provedor de CEP redirecionou a consulta.", 502)
        if response.status_code == 404:
            return 404, None
        if response.status_code != 200:
            return response.status_code, None
        chunks = bytearray()
        for chunk in response.iter_content(4096):
            chunks.extend(chunk)
            if len(chunks) > MAX_CEP_BYTES:
                raise FiscalError("Resposta do serviço de CEP excedeu o limite.", 502)
        try:
            payload = json.loads(chunks.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise FiscalError("Resposta inválida do serviço de CEP.", 502) from None
        if not isinstance(payload, dict):
            return 502, None
        return 200, payload


def _normalizar_resultado(cep: str, logradouro, bairro, municipio, uf, ibge, fonte: str) -> dict:
    sigla = _campo_texto(uf, "uf", 2).upper()
    if sigla not in UF_CODES:
        raise FiscalError("Serviço de CEP retornou uma UF inválida.", 502)
    cidade = _campo_texto(municipio, "municipio", 60)
    logradouro_txt = _campo_texto(logradouro, "logradouro", 60)
    bairro_txt = _campo_texto(bairro, "bairro", 60)
    codigo = _campo_texto(ibge, "ibge", 7)
    if codigo:
        try:
            codigo = validar_codigo_ibge(codigo, sigla)
        except FiscalError:
            codigo = ""
    if not codigo and cidade:
        resolvido = resolver_municipio_ibge(sigla, cidade)
        if resolvido:
            codigo = resolvido["ibge"]
            cidade = resolvido["municipio"]
    return {
        "cep": cep,
        "logradouro": logradouro_txt,
        "bairro": bairro_txt,
        "municipio": cidade,
        "uf": sigla,
        "ibge": codigo,
        "fonte": fonte,
    }


def _consultar_viacep(cep: str) -> tuple[str, dict | None]:
    # URL fixa, contendo exclusivamente os 8 dígitos validados do CEP.
    status, data = _ler_json_limitado(f"https://viacep.com.br/ws/{cep}/json/")
    if status == 404 or (status == 200 and isinstance(data, dict) and data.get("erro") in (True, "true")):
        return "not_found", None
    if status != 200 or not data:
        return "error", None
    return "ok", _normalizar_resultado(
        cep=cep,
        logradouro=data.get("logradouro"),
        bairro=data.get("bairro"),
        municipio=data.get("localidade"),
        uf=data.get("uf"),
        ibge=data.get("ibge"),
        fonte="viacep",
    )


def _consultar_brasilapi(cep: str) -> tuple[str, dict | None]:
    # URL fixa de fallback, contendo exclusivamente os 8 dígitos validados do CEP.
    status, data = _ler_json_limitado(f"https://brasilapi.com.br/api/cep/v2/{cep}")
    if status == 404:
        return "not_found", None
    if status != 200 or not data:
        return "error", None
    return "ok", _normalizar_resultado(
        cep=cep,
        logradouro=data.get("street"),
        bairro=data.get("neighborhood"),
        municipio=data.get("city"),
        uf=data.get("state"),
        ibge=None,
        fonte="brasilapi",
    )


def buscar_cep(cep: str, *, actor: str = "") -> dict:
    """Consulta CEP validando 8 dígitos, com rate limit, dedup in-flight, circuit breaker, cache e fallback."""
    import requests

    if not isinstance(cep, str) or not CEP_PATTERN.fullmatch(cep):
        raise FiscalError("Informe um CEP válido com exatamente 8 dígitos numéricos.", 400)

    _verificar_rate_limit(actor)

    agora = time.monotonic()
    with _cache_lock:
        guardado = _cep_cache.get(cep)
        if guardado and agora - guardado[0] < CACHE_TTL_SECONDS:
            return {**guardado[1], "fonte": "cache"}

    with _inflight_lock:
        em_andamento = _inflight.get(cep)
        if em_andamento is None:
            evento = threading.Event()
            compartilhado: dict = {}
            _inflight[cep] = (evento, compartilhado)
            lider = True
        else:
            evento, compartilhado = em_andamento
            lider = False

    if not lider:
        if not evento.wait(timeout=8.0):
            raise FiscalError("Consulta de CEP demorou além do limite. Preencha manualmente.", 503)
        if "error" in compartilhado:
            raise compartilhado["error"]
        if "result" in compartilhado:
            return {**compartilhado["result"], "fonte": "cache"}
        raise FiscalError("Sem conexão para consultar o CEP agora. Preencha o endereço manualmente.", 503)

    try:
        _verificar_circuit_breaker()
        if not _provider_semaphore.acquire(timeout=1.0):
            raise FiscalError("Muitas consultas de CEP simultâneas. Tente novamente em instantes.", 503)
        try:
            encontrou_404 = False
            teve_erro = False
            for consultar in (_consultar_viacep, _consultar_brasilapi):
                try:
                    estado, resultado = consultar(cep)
                except (requests.RequestException, OSError, FiscalError):
                    teve_erro = True
                    continue
                if estado == "not_found":
                    encontrou_404 = True
                    continue
                if estado == "error":
                    teve_erro = True
                    continue
                if estado == "ok" and resultado:
                    _registrar_sucesso_provedor()
                    # Não cacheia resultado com ibge vazio para permitir nova resolução.
                    if resultado.get("ibge"):
                        with _cache_lock:
                            if len(_cep_cache) >= CACHE_MAX_ITEMS:
                                mais_antigo = min(_cep_cache, key=lambda chave: _cep_cache[chave][0])
                                _cep_cache.pop(mais_antigo, None)
                            _cep_cache[cep] = (time.monotonic(), resultado)
                    compartilhado["result"] = resultado
                    return resultado

            if encontrou_404 and not teve_erro:
                _registrar_sucesso_provedor()
                erro = FiscalError("CEP não encontrado. Preencha o endereço manualmente.", 404)
            else:
                _registrar_falha_provedor()
                erro = FiscalError("Sem conexão para consultar o CEP agora. Preencha o endereço manualmente.", 503)
            compartilhado["error"] = erro
            raise erro
        finally:
            _provider_semaphore.release()
    except FiscalError as erro:
        compartilhado["error"] = erro
        raise
    finally:
        with _inflight_lock:
            _inflight.pop(cep, None)
        evento.set()
