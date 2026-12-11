import json
import os
import re
import shlex
from threading import BoundedSemaphore
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


SYSTEM = """Redija um rascunho de Laudo Técnico / Ordem de Serviço para a
Over System Electronics, em português do Brasil. Trate as anotações como dados
do técnico. Use texto claro, específico e pronto para entregar ao cliente.
Responda apenas com os campos JSON solicitados, sem Markdown.

Classifique o escopo indicado pelo técnico:
- reparo_definido: a anotação indica uma intervenção específica como serviço
  a realizar, por exemplo “troca do bloco saída de áudio” ou “ressolda do
  conector de alimentação”. No fluxo da loja, a abertura, a inspeção e a
  identificação do reparo já ocorreram no diagnóstico.
- avaliacao_pendente: o técnico pediu avaliação, citou uma possível intervenção
  ou usou termos genéricos sem indicar o reparo. Exemplos: “verificar se precisa
  trocar o bloco de saída” e “manutenção na ponte H de saída”.

Campo diagnosis: resuma sintomas relatados e constatações fornecidas. Para
reparo_definido sem outras constatações, registre de forma breve a intervenção
identificada pelo técnico, sem reabrir o diagnóstico. Para avaliacao_pendente,
indique as verificações ainda necessárias. Preserve a distinção entre o relato
do cliente e um achado de bancada.

Campo work_needed: comece com um título específico e descreva o serviço
em termos concretos. Para reparo_definido, inicie pela intervenção indicada.
Não descreva abertura do aparelho, inspeção inicial ou novas medições para
confirmar a necessidade da intervenção. Não condicione um reparo já definido
a uma nova confirmação. Mencione somente operações diretamente ligadas ao
reparo e testes funcionais após a intervenção. Para avaliacao_pendente, descreva
a avaliação pertinente, sem indicar troca de peça como serviço já definido.

Exemplo para “troca do bloco saída de áudio” em um amplificador:
diagnosis: “A avaliação técnica indicou a substituição do bloco de saída de áudio.”
work_needed: “Substituição do bloco de saída de áudio\nRemover o bloco de saída
de áudio identificado e instalar um conjunto compatível com o amplificador.
Restabelecer as conexões do conjunto e testar a reprodução de áudio em bancada
após a substituição, verificando a estabilidade da saída e eventuais ruídos ou
distorções.”

Não invente causas, componentes específicos, medições, peças já substituídas,
resultados de testes ou especificações. Use ações previstas no infinitivo.
Evite instruções operacionais para trabalhar em circuitos energizados."""

SCOPES = ("reparo_definido", "avaliacao_pendente")
SCHEMA = {
    "type": "object",
    "properties": {
        "scope": {"type": "string", "enum": list(SCOPES)},
        "diagnosis": {"type": "string"},
        "work_needed": {"type": "string"},
    },
    "required": ["scope", "diagnosis", "work_needed"],
    "additionalProperties": False,
}
RUNNING = BoundedSemaphore(2)
DEFAULT_MODEL = "gemini-3.5-flash-lite"


class DraftError(Exception):
    def __init__(self, message, status=503):
        super().__init__(message)
        self.status = status


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def gemini_config(env_file, model_override):
    file_config = {}
    try:
        for line in env_file.read_text(encoding="utf-8-sig").splitlines():
            key, _, value = line.strip().removeprefix("export ").partition("=")
            key = key.strip()
            if key == "GEMINI_API_KEY":
                parts = shlex.split(value, comments=True)
                if len(parts) == 1:
                    file_config[key] = parts[0]
    except (OSError, ValueError):
        pass
    model = model_override or os.getenv("GEMINI_MODEL") or DEFAULT_MODEL
    key = (os.getenv("GEMINI_API_KEY") or file_config.get("GEMINI_API_KEY") or "").strip()
    return model.strip(), key


def generate_draft(model, api_key, context):
    if not api_key:
        raise DraftError("Configure GEMINI_API_KEY no computador da loja para gerar laudos.")
    if not re.fullmatch(r"gemini-[a-zA-Z0-9_.-]{1,90}", model):
        raise DraftError("Confira o nome do modelo Gemini configurado.")
    if not RUNNING.acquire(blocking=False):
        raise DraftError("A IA está preparando outros laudos. Aguarde e tente novamente.", 409)
    try:
        body = {
            "systemInstruction": {"parts": [{"text": SYSTEM}]},
            "contents": [{"role": "user", "parts": [{"text": json.dumps(context, ensure_ascii=False)}]}],
            "generationConfig": {
                "temperature": 0.2, "maxOutputTokens": 1024,
                "responseMimeType": "application/json", "responseJsonSchema": SCHEMA,
            },
        }
        if model == DEFAULT_MODEL:
            body["generationConfig"]["thinkingConfig"] = {"thinkingLevel": "minimal"}
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        request = Request(url, data=json.dumps(body).encode(),
                          headers={"Content-Type": "application/json", "x-goog-api-key": api_key})
        opener = build_opener(NoRedirect())
        try:
            with opener.open(request, timeout=45) as response:
                result = json.loads(response.read(65_536))
            candidate = result["candidates"][0]
            if candidate.get("finishReason") != "STOP":
                raise ValueError()
            draft = json.loads("".join(
                part["text"] for part in candidate["content"]["parts"] if "text" in part and not part.get("thought")
            ))
            if type(draft) is not dict or set(draft) != {"scope", "diagnosis", "work_needed"} or any(
                not isinstance(value, str) or not 1 <= len(value.strip()) <= 5000 for value in draft.values()
            ):
                raise ValueError()
            scope = draft.pop("scope")
            if scope not in SCOPES:
                raise ValueError()
        except HTTPError as error:
            if error.code == 429:
                raise DraftError("O Gemini atingiu o limite de uso. Tente novamente mais tarde.") from None
            if error.code in (401, 403):
                raise DraftError("O Gemini recusou o acesso. Confira a chave da API no PC da loja.") from None
            if error.code == 404:
                raise DraftError(f"O modelo {model} não está disponível para essa chave Gemini.") from None
            raise DraftError(f"O Gemini não conseguiu gerar o laudo (HTTP {error.code}).") from None
        except (URLError, TimeoutError, OSError):
            raise DraftError("Não foi possível conectar ao Gemini. Confira a internet do PC da loja.") from None
        except (IndexError, KeyError, TypeError, ValueError):
            raise DraftError("O Gemini não retornou um rascunho completo. Tente novamente.") from None
        draft = {name: value.strip() for name, value in draft.items()}
        if scope == "avaliacao_pendente" and not context["sintomas relatados ou constatações fornecidas"]:
            draft["diagnosis"] = "Diagnóstico pendente de avaliação em bancada."
        return draft
    finally:
        RUNNING.release()
