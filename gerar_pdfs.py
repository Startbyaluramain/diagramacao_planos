import base64
import re
import unicodedata
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote

import frontmatter
import markdown
from jinja2 import Environment, FileSystemLoader
from PIL import Image, ImageFilter, ImageOps
from playwright.sync_api import sync_playwright

PASTA_ENTRADA = Path("entrada_md")
PASTA_SAIDA = Path("saida_pdf")
PASTA_TEMPLATES = Path("templates")
PASTA_ASSETS = Path("assets")
SUFIXO_COMPLEMENTAR = "_atividades"  # Ex.: aula1_4717_atividades.md

PASTA_SAIDA.mkdir(exist_ok=True)


def caminho_para_data_uri(caminho: Path) -> str:
    """Converte assets fixos do template sem alterar dimensões ou filtros."""
    if not caminho.exists():
        return ""
    ext = caminho.suffix.lower()
    mimes = {
        ".svg": "image/svg+xml",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".gif": "image/gif",
    }
    mime = mimes.get(ext, "image/png")
    dados = base64.b64encode(caminho.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{dados}"


def img_para_data_uri(nome_arquivo: str) -> str:
    return caminho_para_data_uri(PASTA_ASSETS / nome_arquivo)


def processar_imagem_conteudo(
    caminho: Path,
    largura_max: int = 1400,
    largura_min_alerta: int = 1000,
    aplicar_nitidez: bool = True,
) -> str:
    """Valida resolução, padroniza tamanho e otimiza imagens inseridas nos .md."""
    if not caminho.exists():
        return ""

    if caminho.suffix.lower() == ".svg":
        return caminho_para_data_uri(caminho)

    with Image.open(caminho) as img:
        img = ImageOps.exif_transpose(img)
        largura, altura = img.size

        if largura < largura_min_alerta:
            print(
                f"  ⚠️  Baixa resolução ({largura}x{altura}px, mínimo recomendado {largura_min_alerta}px): {caminho.name}"
            )

        if largura > largura_max:
            proporcao = largura_max / largura
            nova_altura = max(1, int(altura * proporcao))
            img = img.resize((largura_max, nova_altura), Image.Resampling.LANCZOS)

        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGBA")

        if aplicar_nitidez:
            img = img.filter(
                ImageFilter.UnsharpMask(radius=1.0, percent=110, threshold=3)
            )

        buffer = BytesIO()
        img.save(buffer, format="PNG", optimize=True)
        dados = base64.b64encode(buffer.getvalue()).decode("ascii")
        return f"data:image/png;base64,{dados}"


def embutir_imagens_locais(texto_md: str, pasta_md: Path) -> str:
    """Aceita caminho relativo à pasta do .md ou à raiz do projeto, valida e embute."""
    padrao_img = re.compile(r"!\[(.*?)\]\((?!https?://|data:)(.*?)\)")
    linhas_processadas = []

    for linha in texto_md.splitlines():
        em_tabela = linha.lstrip().startswith("|")
        largura_min = 500 if em_tabela else 1000

        def substituir(match):
            alt = match.group(1)
            caminho_limpo = unquote(match.group(2).strip().strip("<>")).replace("\\", "/")
            arq_img = (pasta_md / caminho_limpo).resolve()
            if not arq_img.exists():
                arq_img = Path(caminho_limpo).resolve()

            if not arq_img.exists():
                print(f"  ❌ Imagem não encontrada: {caminho_limpo}")
                return match.group(0)

            data_uri = processar_imagem_conteudo(
                arq_img,
                largura_max=1400,
                largura_min_alerta=largura_min,
            )
            return f"![{alt}]({data_uri})"

        linhas_processadas.append(padrao_img.sub(substituir, linha))

    return "\n".join(linhas_processadas)


def normalizar_listas_md(texto: str) -> str:
    """Garante linha em branco antes de listas com marcadores para renderizar <ul> corretamente."""
    linhas = texto.splitlines()
    resultado = []
    for linha in linhas:
        eh_item_lista = bool(re.match(r"^\s*[-*]\s+", linha))
        if eh_item_lista and resultado:
            anterior = resultado[-1]
            anterior_eh_lista = bool(re.match(r"^\s*[-*]\s+", anterior))
            if (
                anterior.strip()
                and not anterior_eh_lista
                and not anterior.lstrip().startswith(("#", "|", ">"))
            ):
                resultado.append("")
        resultado.append(linha)
    return "\n".join(resultado)


def md_para_html(texto: str) -> str:
    if not texto or not texto.strip():
        return ""
    texto_normalizado = normalizar_listas_md(texto.strip())
    return markdown.markdown(
        texto_normalizado,
        extensions=["tables", "fenced_code", "nl2br"],
    )


def converter_blocos_em_tabela_html(texto_md: str) -> str:
    """Converte blocos [Atividade] / [Orientações] em tabela HTML automaticamente."""
    linhas = texto_md.splitlines()
    saida = []
    linhas_tabela = []
    estado = None  # "atv" | "ori" | None
    atv_buf = []
    ori_buf = []

    def fechar_linha():
        nonlocal atv_buf, ori_buf
        if atv_buf or ori_buf:
            linhas_tabela.append(
                ("\n".join(atv_buf).strip(), "\n".join(ori_buf).strip())
            )
            atv_buf, ori_buf = [], []

    def fechar_tabela():
        nonlocal estado
        fechar_linha()
        if linhas_tabela:
            corpo = "".join(
                f"<tr><td>{md_para_html(a)}</td><td>{md_para_html(o)}</td></tr>"
                for a, o in linhas_tabela
            )
            tabela_html = (
                "<table><thead><tr>"
                "<th>Atividades</th><th>Orientações</th>"
                f"</tr></thead><tbody>{corpo}</tbody></table>"
            )
            saida.append("")
            saida.append(tabela_html)
            saida.append("")
            linhas_tabela.clear()
        estado = None

    for linha in linhas:
        if re.match(r"^\s*\[atividades?\]\s*$", linha, re.IGNORECASE):
            fechar_linha()
            estado = "atv"
            continue

        if re.match(r"^\s*\[orienta[çc][õo]es?\]\s*$", linha, re.IGNORECASE):
            estado = "ori"
            continue

        if re.match(r"^\s*\[fim(?:\s+da\s+tabela)?\]\s*$", linha, re.IGNORECASE):
            fechar_tabela()
            continue

        # Fecha a tabela automaticamente se vier uma citação (>) ou subtítulo (#) após Orientações
        if estado == "ori" and re.match(r"^\s*(>|#{1,6}\s)", linha):
            fechar_tabela()
            saida.append(linha)
            continue

        if estado == "atv":
            atv_buf.append(linha)
        elif estado == "ori":
            ori_buf.append(linha)
        else:
            saida.append(linha)

    fechar_tabela()
    return "\n".join(saida)


def limpar_unicode_md(texto: str) -> str:
    """Normaliza acentos (NFC) e remove caracteres invisíveis de copiar/colar."""
    texto_nfc = unicodedata.normalize("NFC", texto)
    return re.sub(r"[\u200b-\u200d\u2060\ufeff]", "", texto_nfc)


def extrair_secoes(corpo_md: str, pasta_md: Path) -> dict:
    corpo_limpo = limpar_unicode_md(corpo_md)
    secoes = {}
    chave_atual = None
    buffer = []

    mapa_chaves = {
        "habilidade": "habilidade",
        "habilidades": "habilidade",
        "conteúdos": "conteudos",
        "objetivos de aprendizagem": "objetivos",
        "o que os estudantes aprenderão?": "o_que_aprenderao",
        "recursos e materiais": "recursos",
        "1. ponto de partida": "ponto_partida",
        "reflexão inicial": "reflexao_inicial",
        "2. prática guiada": "pratica_guiada_intro",
        "proposta": "proposta",
        "desenvolvimento": "desenvolvimento",
        "para ampliar a mediação": "ampliar_mediacao",
        "fique atento": "fique_atento",
        "4. fechamento": "fechamento_intro",
        "resultado esperado": "resultado_esperado",
        "teste": "teste",
        "verificação da aprendizagem": "verificacao_aprendizagem",
        "como verificar se os estudantes alcançaram os objetivos da aula?": "verificacao_aprendizagem",
        "como verificar se os estudantes alcançaram o objetivo da aula?": "verificacao_aprendizagem",
    }

    for linha in corpo_limpo.splitlines():
        match = re.match(r"^\s*(#{2,3})\s+(.+?)\s*$", linha)
        if match:
            titulo_limpo = re.sub(r"\*+", "", match.group(2)).strip().lower()
            if titulo_limpo in mapa_chaves:
                if chave_atual:
                    secoes[chave_atual] = "\n".join(buffer).strip()
                chave_atual = mapa_chaves[titulo_limpo]
                buffer = []
                continue
        if chave_atual:
            buffer.append(linha)

    if chave_atual:
        secoes[chave_atual] = "\n".join(buffer).strip()

    return {
        k: md_para_html(embutir_imagens_locais(v, pasta_md))
        for k, v in secoes.items()
    }


def extrair_secoes_efai(corpo_md: str, pasta_md: Path) -> dict:
    """Separa pelos cabeçalhos ## e absorve '## Atividade(s) ...' dentro de Momento plataforma."""
    corpo_limpo = limpar_unicode_md(corpo_md)

    mapa_chaves = {
        "habilidade bncc": "habilidade",
        "habilidades bncc": "habilidade",
        "habilidade": "habilidade",
        "habilidades": "habilidade",
        "objetivo de aprendizagem": "objetivo",
        "objetivos de aprendizagem": "objetivo",
        "recursos e materiais": "recursos",
        "aquecimento": "aquecimento",
        "momento plataforma": "momento_plataforma",
        "arremate": "arremate",
        "mão na massa": "mao_na_massa",
        "atividades extras": "atividades_extras",
        "diário de bordo": "diario_de_bordo",
    }

    secoes_raw = {}
    chave_atual = None

    for linha in corpo_limpo.splitlines():
        match = re.match(r"^\s*##\s+(.+?)\s*$", linha)
        if match:
            titulo_original = re.sub(r"\*+", "", match.group(1)).strip().rstrip(":")
            titulo_limpo = titulo_original.lower()

            if titulo_limpo in mapa_chaves:
                chave_atual = mapa_chaves[titulo_limpo]
                secoes_raw.setdefault(chave_atual, [])
                continue

            # Incorpora "## Atividade(s) X - Aplicando conhecimentos" dentro de Momento plataforma
            if re.match(r"^atividades?\b", titulo_limpo):
                chave_atual = "momento_plataforma"
                secoes_raw.setdefault(chave_atual, [])
                secoes_raw[chave_atual].append(f"\n### {titulo_original}")
                continue

            chave_atual = None
            continue

        if chave_atual:
            secoes_raw[chave_atual].append(linha)

    secoes_html = {}
    for chave, linhas in secoes_raw.items():
        texto_md = "\n".join(linhas).strip()
        if not texto_md:
            continue
        texto_md = embutir_imagens_locais(texto_md, pasta_md)
        if chave == "momento_plataforma":
            texto_md = converter_blocos_em_tabela_html(texto_md)
        secoes_html[chave] = md_para_html(texto_md)

    return secoes_html


def mesclar_secoes_efai(secoes_base: dict, secoes_comp: dict) -> dict:
    """Mescla o .md complementar ao principal (concatenando seções repetidas como Momento plataforma)."""
    resultado = dict(secoes_base)
    for chave, html_comp in secoes_comp.items():
        if chave in resultado and resultado[chave]:
            resultado[chave] = f"{resultado[chave]}\n{html_comp}"
        else:
            resultado[chave] = html_comp
    return resultado


def selecionar_assets(nivel: str, trilha: str) -> dict:
    logo_uri = img_para_data_uri("logo_start.svg")

    if nivel == "EFAI":
        return {
            "topo_efai": img_para_data_uri("cabeçalho efai.svg"),
            "rodape_efai_esq": img_para_data_uri("icones efai.svg"),
            "logo_efai_dir": logo_uri,
        }

    if nivel == "EFAF":
        cabecalho_uri = img_para_data_uri("cabecalho_efaf.png")
        if trilha == "programacao":
            rodape_esq_uri = img_para_data_uri("icones_efaf_programacao.png")
        else:
            rodape_esq_uri = img_para_data_uri("icones_efaf_cultura_digital.png")
        altura_rodape_esq = "58px"
    else:
        rodape_esq_uri = img_para_data_uri("figuras_em.png")
        altura_rodape_esq = "26px"
        if trilha == "programacao":
            cabecalho_uri = img_para_data_uri("cabecalho_em_programacao.png")
        else:
            cabecalho_uri = img_para_data_uri("cabecalho_em_cultura_digital.png")

    return {
        "logo_uri": logo_uri,
        "cabecalho_uri": cabecalho_uri,
        "rodape_esq_uri": rodape_esq_uri,
        "altura_rodape_esq": altura_rodape_esq,
    }


def processar_todos():
    env = Environment(loader=FileSystemLoader(str(PASTA_TEMPLATES)))
    template_padrao = env.get_template("plano.html")
    template_efai = env.get_template("plano_efai.html")

    todos_mds = sorted(PASTA_ENTRADA.rglob("*.md"))
    if not todos_mds:
        print(f"Nenhum arquivo .md encontrado em {PASTA_ENTRADA.resolve()}")
        return

    sufixo_completo = f"{SUFIXO_COMPLEMENTAR}.md"
    arquivos_md = [a for a in todos_mds if not a.name.lower().endswith(sufixo_completo)]
    arquivos_comp = [a for a in todos_mds if a.name.lower().endswith(sufixo_completo)]

    # Alerta se houver arquivo complementar sem o .md principal correspondente
    for comp in arquivos_comp:
        nome_principal = comp.name[:-len(sufixo_completo)] + ".md"
        if not (comp.parent / nome_principal).exists():
            print(
                f"⚠️  Arquivo complementar sem plano principal: {comp.relative_to(PASTA_ENTRADA)} "
                f"(esperado: {nome_principal})"
            )

    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page()

        for arquivo in arquivos_md:
            post = frontmatter.load(arquivo, encoding="utf-8-sig")
            meta = post.metadata

            nivel = (meta.get("nivel") or "EFAF").strip().upper()
            trilha = (meta.get("trilha") or "cultura_digital").strip().lower()
            tempos = meta.get("tempos") or {}
            assets = selecionar_assets(nivel, trilha)

            mesclado = False
            if nivel == "EFAI":
                secoes = extrair_secoes_efai(post.content, arquivo.parent)

                arquivo_comp = arquivo.with_name(f"{arquivo.stem}{SUFIXO_COMPLEMENTAR}.md")
                if arquivo_comp.exists():
                    post_comp = frontmatter.load(arquivo_comp, encoding="utf-8-sig")
                    secoes_comp = extrair_secoes_efai(post_comp.content, arquivo_comp.parent)
                    secoes = mesclar_secoes_efai(secoes, secoes_comp)
                    mesclado = True

                if not secoes:
                    print(
                        f"  ⚠️  Nenhuma seção '##' reconhecida em {arquivo.name} "
                        f"(conteúdo lido: {len(post.content)} caracteres)."
                    )

                html_renderizado = template_efai.render(
                    meta=meta,
                    tempos=tempos,
                    s=secoes,
                    assets=assets,
                )
            else:
                secoes = extrair_secoes(post.content, arquivo.parent)
                html_renderizado = template_padrao.render(
                    meta=meta,
                    nivel=nivel,
                    trilha=trilha,
                    tempos=tempos,
                    s=secoes,
                    assets=assets,
                )

            page.set_content(html_renderizado, wait_until="networkidle")
            page.evaluate("() => document.fonts.ready")

            # Libera quebra de página apenas em linhas de tabela muito altas
            page.evaluate("""
                () => {
                    document.querySelectorAll('.momento-plataforma tbody tr').forEach(tr => {
                        if (tr.getBoundingClientRect().height > 260) {
                            tr.classList.add('linha-longa');
                        }
                    });
                }
            """)

            # Auto-balanceamento: evita página final "órfã" com poucas linhas
            page.evaluate("""
                () => {
                    const alturaA4Px = 1122;
                    const alturaTotal = document.body.scrollHeight;
                    const resto = alturaTotal % alturaA4Px;
                    if (alturaTotal > alturaA4Px && resto > 0 && resto < (alturaA4Px * 0.20)) {
                        document.body.classList.add('modo-compacto');
                    }
                }
            """)

            caminho_relativo = arquivo.relative_to(PASTA_ENTRADA)
            caminho_pdf = (PASTA_SAIDA / caminho_relativo).with_suffix(".pdf")
            caminho_pdf.parent.mkdir(parents=True, exist_ok=True)

            try:
                page.pdf(
                    path=str(caminho_pdf),
                    format="A4",
                    print_background=True,
                    display_header_footer=False,
                    margin={
                        "top": "0mm",
                        "bottom": "0mm",
                        "left": "0mm",
                        "right": "0mm",
                    },
                )
            except PermissionError:
                print(
                    f"  ⚠️  PDF aberto em outro programa (feche e rode de novo): {caminho_pdf.name}"
                )
                continue

            if nivel == "EFAI":
                info_tipo = "EFAI + atividades" if mesclado else "EFAI"
            else:
                info_tipo = f"{nivel} | {trilha}"

            print(f"Gerado: {caminho_pdf.relative_to(PASTA_SAIDA)} [{info_tipo}]")

        browser.close()


if __name__ == "__main__":
    processar_todos()