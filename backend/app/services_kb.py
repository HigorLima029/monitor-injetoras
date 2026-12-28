"""Serviços já feitos (relatos do Auvo) como fonte de conhecimento da Senhora Chen.

Privacidade: os relatos falam de outros clientes e de pessoas. O texto que vai para a IA sai SEM nome
de cliente, de pessoa, telefone, e-mail, documento, endereço, data, número de série ou link, para
qualquer usuário. De qual serviço veio (cliente, técnico, link) volta por fora, só para a equipe.
"""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter, defaultdict

from .knowledge import tokens as _tokens

MIN_REPORT = 40      # relato menor que isso ("ok", "feito") não ensina nada
MAX_RESULTS = 3
MAX_TEXT = 600
MASK = "[...]"

# Palavras de razão social que não identificam ninguém (e aparecem nos relatos como termo comum)
_GENERIC = set("""ltda me epp eireli sa cia industria industrias industrial comercio comercial plastico plasticos
plast injetados injetora injetoras injecao molde moldes embalagens embalagem artefatos produtos servicos ferramentaria
metalurgica tecnica tecnologia brasil do da de dos das com para e grupo importacao exportacao utilidades domesticas
pecas maquinas equipamentos componentes termoplasticos termoplastico polimeros borracha filial matriz unidade nova
bomba motor filtro oleo agua zona bico rosca servo painel cabo sensor""".split())
_NAMES = set("""adriano adriana alan alessandro alex alexandre aline amanda ana anderson andre andrea andreia antonio
arthur augusto beatriz bernardo bianca bruna bruno caio camila carla carlos carolina cesar claudia claudio cristiano
cristina daiane daniel daniela danilo davi david debora denis diego douglas edson eduardo elaine elias emerson erica
everton fabiana fabiano fabio felipe fernanda fernando flavia flavio francisco gabriel gabriela geraldo gilberto
giovana guilherme gustavo helena henrique hugo igor isabela ivan jaqueline jefferson jessica joao joaquim jonas jonathan
jorge jose juliana juliano julio karina kleber larissa leandro leonardo leticia lucas luciana luciano lucio luis luiz
marcela marcelo marcia marcio marcos maria mariana mario mateus matheus mauricio mauro michel michele miguel monica
murilo natalia nelson nilson osvaldo patricia paula paulo pedro priscila rafael rafaela raimundo raquel regina reinaldo
renan renata renato ricardo roberta roberto robson rodolfo rodrigo rogerio ronaldo samuel sandra sebastiao sergio silvia
silvio simone tatiana thais thiago tiago valdir valeria vanessa vicente victor vinicius vitor wagner washington wellington
wesley william wilson""".split())

_PATTERNS = [re.compile(p, re.I) for p in (
    r"https?://\S+|www\.\S+",
    r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+",
    r"\b\d{2}\.?\d{3}\.?\d{3}/\d{4}-?\d{2}\b",                      # CNPJ
    r"\b\d{3}\.\d{3}\.\d{3}-\d{2}\b",                              # CPF
    r"(?:\+?55\s*)?\(?\b\d{2}\)?\s*9?\s?\d{4}[-\s]\d{4}\b",          # telefone
    r"\b9?\d{4}-\d{4}\b",
    r"\b\d{5}-\d{3}\b",                                            # CEP
    r"\b(?:rua|r\.|av\.?|avenida|rodovia|rod\.|estrada|travessa|alameda)\s+[^,.;\n]{3,60}(?:,\s*(?:n[ºo°.]*\s*)?\d+)?",
    r"\b\d{1,2}/\d{1,2}(?:/\d{2,4})?\b(?!\s*(?:bar|mm|pol|\"))|\b\d{4}-\d{2}-\d{2}\b",  # datas
    r"\b(?:n[ºo°.]*\s*(?:de\s*)?s[ée]rie|n[úu]mero de s[ée]rie|s/n|serial|sn)\s*:?\s*[\w./-]*\d[\w./-]*",
    r"\b(?:nf|nota fiscal|o\.?s\.?|ordem de servi[çc]o|pedido|chamado)\s*(?:n[ºo°.]*)?\s*:?\s*\d[\w./-]*",
    r"\b(?:sr|sra|senhor|senhora|dona)\b\.?\s+[^\W\d_]+(?:\s+[A-ZÀ-Ý][^\W\d_]+)*",
)]
# "operador Claudinei", "cliente Fulana Plast": nome que não está em lista nenhuma, pego pelo contexto
_ROLE = re.compile(r"\b((?i:operador|operadora|encarregado|encarregada|supervisor|supervisora|gerente|mec[âa]nico|eletricista|"
                   r"t[ée]cnico|t[ée]cnica|respons[áa]vel|contato|cliente|empresa|respons[áa]veis|acompanhado por|falei com)"
                   r"(?:\s*:)?\s+(?:o |a )?)([A-ZÀ-Ý][^\W\d_]+(?:\s+(?:d[aeo]s?\s+)?[A-ZÀ-Ý][^\W\d_]+)*)")


_NOT_NAME = re.compile(r"(?:.*(?:ou|eu|iu|ava|ram)|que|com|sem|nao|para|por|foi|esta|"
                       r"tem|dos?|das?|de|em|no|na|ao|se|mas|ja|deve|pede|quer|diz)")


def _mask_role(m: re.Match) -> str:
    """Relato todo em maiúsculas: a palavra depois de "OPERADOR" pode ser nome ou verbo (INFORMOU)."""
    name = m.group(2)
    if len(name) > 1 and name.isupper():
        first, _, rest = name.partition(" ")
        if _NOT_NAME.fullmatch(_flat(first)):
            return m.group(0)
        return m.group(1) + MASK + (" " + rest if rest else "")
    return m.group(1) + MASK


# palavras de conversa que não dizem nada do defeito
_CHAT = set("""pode podem podia ser sera esta estao estava ta tao foi fica ficou quando aqui algo alguem alguma algum
parecido parecida acontece acontecendo fazer feito tudo certo ja resolvemos resolver ajuda saber costuma comum causa
tem ter vai cliente visita tecnico""".split())


def tokens(text: str) -> list[str]:
    """Como nos manuais, mas só com o começo da palavra: "recuando", "recua" e "recuo" são o mesmo caso."""
    return [t[:4] if t.isalpha() and len(t) > 4 else t for t in _tokens(text) if t not in _CHAT]


def _flat(text: str) -> str:
    """Minúsculas e sem acento, com o MESMO tamanho do original (para mascarar na posição certa)."""
    return "".join((unicodedata.normalize("NFKD", c)[0].lower() or c)[:1] for c in text)


def _words(names) -> set[str]:
    return {w for n in names for w in re.findall(r"[^\W_]+", _flat(n or ""))}


def redact(text: str, customers=(), people=(), common=frozenset()) -> str:
    """Tira do texto o que identifica cliente ou pessoa. `common` = palavras de nome de cliente que
    aparecem nos relatos de vários outros clientes (termo comum, não identifica)."""
    for rx in _PATTERNS:
        text = rx.sub(MASK, text)
    text = _ROLE.sub(_mask_role, text)
    secret = {w for w in _words(customers) if len(w) >= 3 and not w.isdigit()} - _GENERIC - set(common)
    secret |= {w for w in _words(people) if len(w) >= 3} - {"dos", "das"}
    secret |= _NAMES
    flat, out, last = _flat(text), [], 0
    for m in re.finditer(r"[^\W_]+", flat):
        if m.group() in secret:
            out += [text[last:m.start()], MASK]
            last = m.end()
    out.append(text[last:])
    clean = re.sub(r"(?:\[\.\.\.\][\s,;]*(?:e\s+)?){2,}", MASK + " ", "".join(out))
    return re.sub(r"[ \t]{2,}", " ", clean).strip()


class ServicesBase:
    """Busca por palavras (BM25, a mesma ideia da base de manuais) nos relatos já concluídos."""

    def __init__(self, store):
        self.store = store
        self._stamp = None
        self._docs: list[dict] = []
        self._df: Counter = Counter()
        self._avg = 1.0
        self._customers: list[str] = []
        self._people: list[str] = []
        self._common: frozenset = frozenset()

    def load(self) -> None:
        stamp = self.store.stamp()
        if stamp == self._stamp:
            return
        rows = self.store.finished_reports()
        self._customers, self._people = self.store.names()
        # palavra do nome de um cliente usada nos relatos de 3+ outros clientes é termo comum
        used = defaultdict(set)
        names = _words(self._customers)
        for r in rows:
            for w in _words([f"{r['orientation']} {r['symptom']} {r['work']} {r['report']}"]) & names:
                if w not in _words([r["customer"]]):
                    used[w].add(r["customer"])
        self._common = frozenset(w for w, cs in used.items() if len(cs) >= 3)
        docs = []
        for r in rows:
            asked = "\n".join(dict.fromkeys(x for x in (r["symptom"], r["orientation"]) if x))
            done = "\n".join(dict.fromkeys(x for x in (r["work"], r["report"]) if x))
            if len(done) < MIN_REPORT:
                continue
            tf = Counter(tokens(f"{asked} {done} {r['pendency']}"))
            docs.append({**r, "asked": asked, "done": done, "tf": tf, "length": sum(tf.values()) or 1})
        self._docs = docs
        self._df = Counter(t for d in docs for t in d["tf"])
        self._avg = sum(d["length"] for d in docs) / len(docs) if docs else 1.0
        self._stamp = stamp

    def __len__(self) -> int:
        self.load()
        return len(self._docs)

    def _clean(self, text: str) -> str:
        t = redact(text, self._customers, self._people, self._common)
        return t if len(t) <= MAX_TEXT else t[:MAX_TEXT].rsplit(" ", 1)[0] + "…"

    def search(self, query: str, k: int = MAX_RESULTS) -> list[dict]:
        """Os casos mais parecidos: textos já sem identificação + `task_id` para a origem."""
        self.load()
        q = set(tokens(query))
        n = len(self._docs)
        if not q or not n:
            return []
        need = min(2, len(q))  # uma palavra solta em comum não é "caso parecido"
        scored = []
        for d in self._docs:
            hit = [t for t in q if t in d["tf"]]
            if len(hit) < need:
                continue
            s = sum(math.log(1 + (n - self._df[t] + 0.5) / (self._df[t] + 0.5)) * d["tf"][t] * 2.4
                    / (d["tf"][t] + 1.4 * (0.3 + 0.7 * d["length"] / self._avg)) for t in hit)
            scored.append((s, d["task_id"], d))
        scored.sort(key=lambda x: x[:2], reverse=True)
        return [{"task_id": d["task_id"], "pedido": self._clean(d["asked"]), "servico": self._clean(d["done"]),
                 "pendencia": self._clean(d["pendency"]), "origem": {
                     "task_id": d["task_id"], "data": d["task_date"][:10], "tipo": d["task_type"],
                     "cliente": d["customer"], "tecnico": d["responsible"], "url": d["task_url"]}}
                for _, _, d in scored[:k]]
