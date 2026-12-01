"""Extrai do Power BI os cards do programa e de cada infovia e grava em data/bi_cards_infovias.json.

Roda DEPOIS de extrair_infovias.py (que gera o arquivo base) e ANTES de atualizar_datas.py.

O que grava
- programa_cards: atualizacao, km, pontos, consorciados, ufs, municipios   (consultas sem filtro de infovia)
- <infovia>:      atualizacao, pontos, subprograma                          (consultas com filtro ID da Infovia)

Regras
- As consultas ficam em scripts/consultas_cards.json (somente configuracao).
- Cada valor e identificado pelo filtro "ID da Infovia" e pelo nome do campo, nunca pela posicao.
- "atualizacao" e normalizada para "Mes/AAAA" (ex.: Outubro/2026) quando o BI devolve mes e ano em
  qualquer formato comum; se nao der para interpretar, o texto original e mantido e o log avisa.
- Chaves que ja existem no JSON (km, ufs, localidades etc. vindas da tabela) NAO sao sobrescritas nas infovias.
- extrair_infovias.py recria o JSON do zero a cada execucao. Por isso, qualquer campo de card que nao
  puder ser lido agora e recuperado da ultima versao publicada (git HEAD), e o log avisa.
- Falha em uma consulta nao derruba a execucao. Se nenhuma data de atualizacao estiver disponivel
  (nem agora, nem na versao anterior), o log emite um aviso do GitHub Actions bem visivel.
"""
import json
import re
import subprocess
import sys
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from extrair_pontos import fetch                                   # noqa: E402
from gerar_cards_infovias import decodificar_dsr, _filtros, _num, _km_br, _infovia  # noqa: E402

BASE = Path(__file__).resolve().parent
DATA = BASE.parent / 'data'
ARQ_BI = DATA / 'bi_cards_infovias.json'
ARQ_CONSULTAS = BASE / 'consultas_cards.json'
INFOVIAS = ['00', '01', '02', '03', '04', '05', '06', '07', '08']

MESES = ['Janeiro', 'Fevereiro', 'Março', 'Abril', 'Maio', 'Junho',
         'Julho', 'Agosto', 'Setembro', 'Outubro', 'Novembro', 'Dezembro']


def _sem_acento(t):
    return unicodedata.normalize('NFD', t).encode('ascii', 'ignore').decode().lower()


def normalizar_mes_ano(valor):
    """'out/26', 'Outubro 2026', '10/2026', '2026-10', 'Atualizado em: Outubro de 2026' -> 'Outubro/2026'."""
    if not isinstance(valor, str):
        return None
    s = re.sub(r'^\s*atualizad[oa]s?\s+em:?\s*', '', valor, flags=re.I).strip()
    t = _sem_acento(s)
    m = re.fullmatch(r'(\d{4})-(\d{1,2})(?:-\d{1,2})?(?:[t ].*)?', t)
    if m:
        mes, ano = int(m.group(2)), m.group(1)
    else:
        m = re.fullmatch(r'(?:\d{1,2}[/.\-])?(\d{1,2})[/.\-](\d{4}|\d{2})', t)
        if m:
            mes, ano = int(m.group(1)), m.group(2)
        else:
            m = re.fullmatch(r'([a-z]{3,9})\.?\s*(?:de|/|-)?\s*(\d{4}|\d{2})', t)
            if not m:
                return None
            abrev = [_sem_acento(x)[:3] for x in MESES]
            if m.group(1)[:3] not in abrev:
                return None
            mes, ano = abrev.index(m.group(1)[:3]) + 1, m.group(2)
    if not 1 <= mes <= 12:
        return None
    if len(ano) == 2:
        ano = '20' + ano
    return f'{MESES[mes - 1]}/{ano}'


def _valor_unico(resposta):
    linhas = decodificar_dsr(resposta)
    if len(linhas) != 1:
        raise ValueError(f'esperado 1 valor, veio {len(linhas)}')
    return next(iter(linhas[0].values()))


def _inteiro(v):
    n = _num(v)
    return None if n is None or n < 0 else int(round(n))


CAMPOS_IV = ('atualizacao', 'pontos', 'subprograma')


def ultima_versao_publicada():
    """data/bi_cards_infovias.json como esta no commit atual (antes de extrair_infovias recriar o arquivo)."""
    try:
        r = subprocess.run(['git', 'show', 'HEAD:data/bi_cards_infovias.json'], cwd=BASE.parent,
                           capture_output=True, timeout=30)
        return json.loads(r.stdout.decode('utf-8')) if r.returncode == 0 else {}
    except Exception:
        return {}


def ler_consultas():
    configs = json.loads(ARQ_CONSULTAS.read_text(encoding='utf-8'))
    if not isinstance(configs, list):
        raise RuntimeError('scripts/consultas_cards.json deve ser uma LISTA de consultas.')
    prog, ivs, avisos = {}, {iv: {} for iv in INFOVIAS}, []
    for i, cfg in enumerate(configs, 1):
        campo = cfg['campos'][0]
        alvo_iv = _infovia(_filtros(cfg).get('ID da Infovia'))
        if _filtros(cfg).get('ID da Infovia') and alvo_iv not in ivs:
            continue                                   # infovia fora da lista conhecida
        try:
            data = fetch(cfg, json.loads(json.dumps(cfg['payload'])))
            bruto = _valor_unico(data)
        except Exception as erro:                      # uma consulta ruim nao derruba as demais
            avisos.append(f"{cfg['id']} ({campo}, {'infovia ' + alvo_iv if alvo_iv else 'programa'}): {str(erro)[:140]}")
            continue
        destino = ivs[alvo_iv] if alvo_iv else prog
        nome = campo.split('.', 1)[-1]
        if nome == 'MêsAno':
            norm = normalizar_mes_ano(bruto) if isinstance(bruto, str) else None
            if norm is None and bruto not in (None, ''):
                avisos.append(f"{cfg['id']} (MêsAno): formato nao reconhecido {bruto!r}; mantido como veio.")
            if bruto not in (None, ''):
                destino.setdefault('atualizacao', norm or str(bruto).strip())
        elif nome == 'Qtd pontos de acesso':
            v = _inteiro(bruto)
            if v is not None:
                destino['pontos'] = v
        elif nome == 'Programas-Concat':
            if isinstance(bruto, str) and bruto.strip():
                destino['subprograma'] = bruto.strip()
        elif not alvo_iv:                              # totais do programa (pagina norte)
            if nome == 'Quantidade de quilômetros de fibra':
                n = _num(bruto)
                if n is not None and n > 0:
                    destino['km'] = _km_br(n)
            elif nome == 'Qtd Consorciados':
                v = _inteiro(bruto)
                if v is not None:
                    destino['consorciados'] = v
            elif nome == "Qtd UF's Atendidas":
                v = _inteiro(bruto)
                if v is not None:
                    destino['ufs'] = v
            elif nome == 'Qtd Municipios Atendidos':
                v = _inteiro(bruto)
                if v is not None:
                    destino['municipios'] = v
    return prog, ivs, avisos


def main():
    if not ARQ_BI.exists():
        raise RuntimeError('data/bi_cards_infovias.json nao existe. Rode scripts/extrair_infovias.py antes.')
    bi = json.loads(ARQ_BI.read_text(encoding='utf-8'))
    prog, ivs, avisos = ler_consultas()

    publicado = ultima_versao_publicada()
    recuperados = []
    base_prog = {**(publicado.get('programa_cards') or {}), **(bi.get('programa_cards') or {})}
    novo_prog = {**base_prog, **prog}
    recuperados += [f'programa_cards.{k}' for k in base_prog if k not in prog]
    bi['programa_cards'] = novo_prog
    for iv in INFOVIAS:
        if iv not in bi or not isinstance(bi[iv], dict):
            continue
        antigo = publicado.get(iv) or {}
        for k in CAMPOS_IV:
            if k in ivs[iv]:
                bi[iv][k] = ivs[iv][k]
            elif bi[iv].get(k) is None and antigo.get(k) is not None:
                bi[iv][k] = antigo[k]
                recuperados.append(f'{iv}.{k}')

    texto = json.dumps(bi, ensure_ascii=False, indent=2)
    tmp = ARQ_BI.with_suffix('.tmp')
    tmp.write_text(texto, encoding='utf-8')
    tmp.replace(ARQ_BI)

    pc = bi['programa_cards']
    print('programa_cards:', json.dumps(pc, ensure_ascii=False))
    print('atualizacao por infovia:', {iv: bi.get(iv, {}).get('atualizacao') for iv in INFOVIAS})
    print('pontos por infovia:', {iv: bi.get(iv, {}).get('pontos') for iv in INFOVIAS})
    for a in avisos[:8]:
        print('  AVISO:', a)
    if len(avisos) > 8:
        print(f'  ... e mais {len(avisos) - 8} aviso(s) semelhantes.')
    if recuperados:
        print(f'  Recuperados da ultima versao publicada ({len(recuperados)}):', ', '.join(recuperados[:12]),
              '...' if len(recuperados) > 12 else '')
    if not any([pc.get('atualizacao')] + [bi.get(iv, {}).get('atualizacao') for iv in INFOVIAS]):
        print('::warning::Nenhuma data de atualizacao (Atualização.MêsAno) foi lida do Power BI. '
              'A Data de referencia do Norte Conectado nao sera atualizada.')
    if avisos:
        print(f'::warning::{len(avisos)} consulta(s) de cards falharam; campos ausentes foram recuperados da ultima versao publicada quando existiam.')


if __name__ == '__main__':
    main()
