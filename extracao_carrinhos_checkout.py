# ----------------------------------------------------------------------------
# Carrinhos para o checkout (MHA) -> parquets no Storage do Supabase
# Roda no GitHub Actions, no mesmo esquema do oc_por_data.
#
# 1. Descobre de onde extrair: data da última atualização da base acumulada
#    (ou a inclusão da OC aberta mais antiga dos últimos REVISITA_DIAS, se for anterior),
#    para não perder OC que ainda estava em separação na rodada passada.
# 2. Extrai o Relatório de Separação Analítica (Agente 000019) só desse período.
# 3. Base acumulada: DROPA tudo a partir dessa data e entra a extração nova.
# 4. Cruza com relatorios/oc_data/oc_data.parquet: OC com FIM DA SEPARAÇÃO
#    preenchido = finalizada = aparece no app.
# 5. Sobe (e carrega a tabela checkout.carrinhos que o app lê, só as últimas APP_HORAS):
#      relatorios/checkout/separacao_analitica.parquet  (base acumulada, por item)
#      relatorios/checkout/carrinhos_oc.parquet         (base do app, por carrinho)
#
# Credenciais (GitHub > Settings > Secrets and variables > Actions):
#   MHA_USUARIO, MHA_SENHA, SUPABASE_SERVICE_KEY
# Para rodar no PC, pode preencher direto nas linhas indicadas abaixo.
# ----------------------------------------------------------------------------
import io
import os
import re
import sys
import tempfile
from datetime import datetime as dt, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import requests
from playwright.sync_api import sync_playwright

MHA_USUARIO = os.environ.get("MHA_USUARIO", "").strip() or ""          # <- ou preencha aqui
MHA_SENHA = os.environ.get("MHA_SENHA", "").strip() or ""              # <- ou preencha aqui
SUPABASE_KEY = os.environ.get("SUPABASE_SERVICE_KEY", "").strip() or ""

CARGA_INICIAL_DIAS = 3       # 1ª rodada (sem base ainda): o app só precisa das OCs recentes
JANELA_DIAS = 45             # base acumulada guarda só esse histórico (mesma janela do oc_data)
APP_HORAS = 48               # o app recebe OCs incluídas ou finalizadas nas últimas 48 h (e as em separação)
REVISITA_DIAS = 3            # OC sem fim da separação até 3 dias atrás é extraída de novo; mais velha que isso é exceção
TIMEOUT_RELATORIO = 20 * 60 * 1000
AGENTE = "000019"

SUPABASE_URL = "https://yyzkjyxstooklojlvteb.supabase.co"
ARQ_OC_DATA = "relatorios/oc_data/oc_data.parquet"
ARQ_BASE = "relatorios/checkout/separacao_analitica.parquet"
ARQ_APP = "relatorios/checkout/carrinhos_oc.parquet"
MHA_LOGIN_URL = "https://tf.mhasistemas.net/arMHAzena_Prod/frmLogin.aspx"
MHA_REL_URL = "https://tf.mhasistemas.net/armhazena_prod/frmRelSeparacao.aspx?Titulo=Ordem+de+Separa%u00e7%u00e3o"


def atualizar_carrinhos():
    for nome, v in [("MHA_USUARIO", MHA_USUARIO), ("MHA_SENHA", MHA_SENHA), ("SUPABASE_SERVICE_KEY", SUPABASE_KEY)]:
        if not v:
            sys.exit(f"{nome} não definido (GitHub > Secrets ou preencha no topo do script).")

    agora = dt.now(ZoneInfo("America/Sao_Paulo")).replace(tzinfo=None)   # runner do GitHub roda em UTC
    cab_sb = {"apikey": SUPABASE_KEY}
    if SUPABASE_KEY.startswith("eyJ"):                                    # chave legada (JWT)
        cab_sb["Authorization"] = f"Bearer {SUPABASE_KEY}"

    def baixar(caminho):
        r = requests.get(f"{SUPABASE_URL}/storage/v1/object/{caminho}", headers=cab_sb, timeout=300)
        if r.status_code in (400, 404):
            return None
        r.raise_for_status()
        return pd.read_parquet(io.BytesIO(r.content))

    def subir(df, caminho, pasta):
        temp = os.path.join(pasta, os.path.basename(caminho))
        df.to_parquet(temp, index=False, compression="zstd")
        with open(temp, "rb") as fh:
            r = requests.post(f"{SUPABASE_URL}/storage/v1/object/{caminho}", data=fh, timeout=300,
                              headers={**cab_sb, "Content-Type": "application/octet-stream", "x-upsert": "true"})
        if not r.ok:
            sys.exit(f"Supabase: erro {r.status_code} ao subir {caminho}: {r.text[:300]}")
        print(f"Supabase: {len(df):,} linhas ({os.path.getsize(temp) / 1e6:.1f} MB) -> {caminho}")

    chave_oc = lambda s: s.astype("string").str.strip().str.replace(r"\.0$", "", regex=True).str.lstrip("0")

    # ===================== 1. DE ONDE EXTRAIR =====================
    base = baixar(ARQ_BASE)
    oc_data = baixar(ARQ_OC_DATA)
    if oc_data is None:
        sys.exit(f"Não achei {ARQ_OC_DATA} no Storage (o oc_por_data precisa ter rodado antes).")
    oc_data["chave"] = chave_oc(oc_data["oc"])
    finalizadas = set(oc_data.loc[oc_data["fim_separacao"].notna(), "chave"])

    if base is None or base.empty:
        corte = (agora - timedelta(days=CARGA_INICIAL_DIAS)).replace(hour=0, minute=0, second=0, microsecond=0)
        print("Base acumulada ainda não existe: carga inicial.")
    else:
        base["chave"] = chave_oc(base["oc"])
        ultima = base["data_inclusao"].max().normalize()
        canceladas = set(base.groupby("chave")["status_item"].agg(lambda s: set(s) <= {"Cancelado", "Separado e Cancelado"})
                             .loc[lambda x: x].index)
        abertas = base.loc[~base["chave"].isin(finalizadas) & ~base["chave"].isin(canceladas)
                           & (base["data_inclusao"] >= (agora - timedelta(days=REVISITA_DIAS)).replace(hour=0, minute=0)),
                           "data_inclusao"]
        corte = min(ultima, abertas.min().normalize()) if not abertas.empty else ultima
        print(f"Última atualização da base: {ultima:%d/%m/%Y} | OC aberta mais antiga: "
              f"{'-' if abertas.empty else f'{abertas.min():%d/%m/%Y}'} | extraindo a partir de {corte:%d/%m/%Y}")

    data_ini, data_fim = corte.strftime("%d/%m/%Y"), agora.strftime("%d/%m/%Y")

    with tempfile.TemporaryDirectory() as pasta:
        # ===================== 2. EXTRAÇÃO =====================
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(accept_downloads=True, locale="pt-BR",
                                          timezone_id="America/Sao_Paulo", viewport={"width": 1600, "height": 1000})
            page = context.new_page()
            alertas = []
            context.on("dialog", lambda dlg: (alertas.append(dlg.message), print(f"  Alerta do MHA: {dlg.message}"), dlg.accept()))

            def diagnostico(pg, nome):
                """Salva print e HTML da tela para baixar em Actions > Artifacts."""
                os.makedirs("diagnostico", exist_ok=True)
                try:
                    pg.screenshot(path=f"diagnostico/{nome}.png", full_page=True)
                    with open(f"diagnostico/{nome}.html", "w", encoding="utf-8") as fh:
                        fh.write(pg.content())
                    print(f"  Diagnóstico salvo: diagnostico/{nome}.png | url: {pg.url}")
                except Exception as e:
                    print(f"  Não consegui salvar diagnóstico: {e}")

            def preencher_data(seletor, valor):
                campo = page.locator(seletor)
                campo.click()
                campo.fill("")
                campo.press_sequentially(valor.replace("/", ""), delay=60)   # respeita a máscara dd/mm/aaaa
                campo.press("Tab")
                if campo.input_value() != valor:
                    campo.fill(valor)                                         # campo sem máscara
                    campo.press("Tab")
                print(f"  {seletor} = {campo.input_value()}")

            try:
                print("Login no MHA...")
                page.goto(MHA_LOGIN_URL, wait_until="load")
                page.fill('xpath=//*[@id="txtCpnCodigo"]', "1")
                page.fill('xpath=//*[@id="txtpltCodigo"]', "02")
                page.fill('xpath=//*[@id="txtusrcodigo"]', MHA_USUARIO)
                page.fill('xpath=//*[@id="txtusrSenha"]', MHA_SENHA)
                with page.expect_navigation():
                    page.click('xpath=//*[@id="btnLogin"]')
                page.wait_for_load_state("load")
                # o MHA fica na própria tela de login e só mostra "OK !" quando entra
                msg = page.locator("body").inner_text()
                if "OK" not in msg:
                    diagnostico(page, "1_login")
                    print("  ATENÇÃO: o MHA não mostrou 'OK !' após o login; tentando seguir mesmo assim.")
                else:
                    print("  Login ok")

                print("Abrindo relatório de separação...")
                page.goto(MHA_REL_URL, wait_until="load")
                page.locator("#chkSEPDATAINCLUSAO").check()     # check() não desmarca se já vier marcado
                page.locator("#chkAGECODIGO").check()
                page.wait_for_timeout(500)
                preencher_data("#pSEPDATAINCLUSAOINI", data_ini)
                preencher_data("#pSEPDATAINCLUSAOFIM", data_fim)
                page.fill("#AGECODIGOINITextBox", AGENTE)
                page.fill("#AGECODIGOFIMTextBox", AGENTE)
                diagnostico(page, "2_filtros")

                print("Clicando em Visualizar...")
                with context.expect_page(timeout=180_000) as nova:          # a janela do relatório abre na hora;
                    page.click("#btnVisualizar")                            # o que demora é carregar dentro dela
                page1 = nova.value
                print(f"  Janela do relatório aberta: {page1.url}")
                page1.wait_for_load_state("load", timeout=TIMEOUT_RELATORIO)

                print("Aguardando o relatório ficar pronto para exportar...")
                exportar = page1.get_by_role("button", name="Exportar este relatório")
                exportar.wait_for(state="visible", timeout=TIMEOUT_RELATORIO)
                exportar.click()
                page1.get_by_role("button", name="Clique aqui para acessar opções", exact=True).click()
                page1.get_by_role("menuitem", name="Somente dados de pasta de").click()
                with page1.expect_download(timeout=TIMEOUT_RELATORIO) as d:
                    page1.get_by_role("button", name="Exportar", exact=True).click()
                download = d.value
                arquivo = os.path.join(pasta, download.suggested_filename or "separacao.xlsx")
                download.save_as(arquivo)
            except Exception as e:
                for i, pg in enumerate(context.pages):
                    diagnostico(pg, f"erro_janela{i}")
                if alertas:
                    print("  Alertas exibidos pelo MHA: " + " | ".join(alertas))
                browser.close()
                sys.exit(f"Falha na extração: {type(e).__name__}: {str(e).splitlines()[0]}")
            browser.close()
        print(f"Separação {data_ini} a {data_fim} extraída.")

        # ===================== 3. TRATAMENTO DO RELATÓRIO =====================
        bruto = pd.read_excel(arquivo, header=None, dtype=str, engine="openpyxl")
        bruto = bruto.apply(lambda s: s.astype("string").str.strip().astype(object).where(s.notna()))
        col0 = bruto[0].fillna("")
        eh_cab = col0.str.startswith("Agente")     # "Agente: ... OC: ... Data Inclusão: ... Data Embarque Previsto: ..."
        eh_tot = col0.str.startswith("Total Sep")  # fecha a OC
        if not eh_cab.any():
            sys.exit("Relatório sem OCs no período. Nada foi enviado.")

        def data_hora(txt):
            m = re.search(r"(\d{2}/\d{2}/\d{4})\s+(\d{2}:\d{2}:\d{2})", str(txt or ""))
            return pd.to_datetime(f"{m.group(1)} {m.group(2)}", format="%d/%m/%Y %H:%M:%S") if m else pd.NaT

        cab = pd.DataFrame({
            "oc": bruto.loc[eh_cab, 8].str.extract(r"(\d+)", expand=False),
            "data_inclusao": bruto.loc[eh_cab, 9].map(data_hora),
            "data_embarque_prevista": bruto.loc[eh_cab, 10].map(data_hora),
        }).reset_index(drop=True)
        cab["bloco"] = cab.index
        bloco = pd.Series(pd.NA, index=bruto.index, dtype="Int64")
        bloco[eh_cab] = range(int(eh_cab.sum()))
        bloco = bloco.ffill()

        colunas = {0: "sku", 1: "descricao", 2: "qtd_solicitada", 3: "status_item", 4: "separador",
                   5: "qtd_separada", 6: "endereco", 10: "carrinho", 11: "box"}
        eh_item = (~eh_cab) & (~eh_tot) & (bruto.index > bruto.index[eh_cab].min()) & col0.ne("") & bruto[3].notna()
        novo = bruto.loc[eh_item, list(colunas)].rename(columns=colunas)
        novo["bloco"] = bloco[eh_item].astype(int)
        novo = novo.merge(cab, on="bloco", how="left").drop(columns="bloco")
        for c in ["qtd_solicitada", "qtd_separada"]:
            novo[c] = pd.to_numeric(novo[c].str.replace(",", ".", regex=False), errors="coerce").fillna(0)
        novo["box"] = novo["box"].fillna("")
        novo["carrinho"] = novo["carrinho"].fillna("")
        novo["atualizado_em"] = agora

        total_rel = pd.to_numeric(bruto.loc[eh_tot, 1], errors="coerce").fillna(0).sum()
        print(f"  {cab['oc'].nunique():,} OCs | peças relatório {total_rel:,.0f} x tratadas {novo['qtd_separada'].sum():,.0f}")
        if round(total_rel) != round(novo["qtd_separada"].sum()):
            print("  ATENÇÃO: total de peças diferente do relatório — confira o layout das colunas.")

        # ===================== 4. BASE ACUMULADA: dropa a partir do corte =====================
        novo["chave"] = chave_oc(novo["oc"])
        if base is None or base.empty:
            final = novo
        else:
            mantem = (base["data_inclusao"] < corte) & ~base["chave"].isin(novo["chave"])
            print(f"  Base: {len(base):,} linhas | dropadas a partir de {corte:%d/%m/%Y}: {(~mantem).sum():,} | novas: {len(novo):,}")
            final = pd.concat([base[mantem], novo], ignore_index=True)
        final = final[final["data_inclusao"] >= agora - timedelta(days=JANELA_DIAS)]
        final = final.sort_values(["data_inclusao", "oc"], kind="stable").reset_index(drop=True)

        # ===================== 5. BASE DO APP: carrinhos já separados (OC finalizada ou ainda em separação) =====================
        status_fora = {"Cancelado", "Separado e Cancelado"}
        # separação da OC acabou = fim da separação no OC por data OU nenhum item pendente no relatório
        pendente = final[final["status_item"].eq("Pendente")].groupby("chave").size()
        v = final[~final["status_item"].isin(status_fora)
                  & ~final["carrinho"].str.match(r"^CARRINHO_", case=False)      # carrinhos provisórios do MHA
                  & (final["qtd_separada"] > 0)]
        app = v.groupby(["chave", "carrinho"]).agg(
            oc=("oc", "first"),
            box=("box", lambda s: s[s != ""].mode().iat[0] if (s != "").any() else ""),
            qtd_pecas=("qtd_separada", "sum"),
            qtd_skus=("sku", "nunique"),
            separador=("separador", lambda s: ", ".join(sorted(set(s.dropna())))),
            limite_expedicao=("data_embarque_prevista", "first"),
        ).reset_index()
        app["qtd_pecas"] = app["qtd_pecas"].astype(int)
        app["qtd_carrinhos"] = app.groupby("chave")["carrinho"].transform("nunique")
        app = app.merge(oc_data[["chave", "pedido_linx", "nf", "fim_separacao", "fim_conferencia"]]
                        .drop_duplicates("chave"), on="chave", how="left")
        app["transportadora"] = ""  # virá de outro relatório
        app["sep_finalizada"] = app["chave"].isin(finalizadas) | ~app["chave"].isin(pendente.index)
        app = app.merge(final.groupby("chave")["data_inclusao"].min().rename("data_inclusao"), on="chave", how="left")
        app = app[["oc", "carrinho", "box", "qtd_pecas", "transportadora", "limite_expedicao", "fim_separacao",
                   "fim_conferencia", "nf", "pedido_linx", "qtd_skus", "qtd_carrinhos", "separador", "sep_finalizada", "data_inclusao"]] \
            .sort_values(["limite_expedicao", "oc", "carrinho"]).reset_index(drop=True)
        print(f"App: {len(app):,} carrinhos em {app['oc'].nunique():,} OCs "
              f"({app.loc[app['sep_finalizada'], 'oc'].nunique():,} com separação finalizada)")

        # ===================== 6. ENVIO =====================
        if base is not None and not base.empty and len(final) < 0.5 * len(base):
            sys.exit("Base final menos da metade da anterior; envio cancelado por segurança.")
        subir(final.drop(columns="chave"), ARQ_BASE, pasta)
        subir(app, ARQ_APP, pasta)

        # ===================== 7. TABELA DO APP (checkout.carrinhos via função) =====================
        janela = agora - timedelta(hours=APP_HORAS)
        recentes = app[(app["fim_separacao"] >= janela) | (app["data_inclusao"] >= janela)
                       | (~app["sep_finalizada"] & (app["data_inclusao"] >= agora - timedelta(days=REVISITA_DIAS)))].copy()
        for c in ["limite_expedicao", "fim_separacao"]:
            recentes[c] = recentes[c].dt.strftime("%Y-%m-%dT%H:%M:%S")
        dados = recentes[["oc", "carrinho", "box", "qtd_pecas", "transportadora", "limite_expedicao", "fim_separacao", "sep_finalizada"]] \
            .astype(object).where(recentes.notna(), None).to_dict("records")
        r = requests.post(f"{SUPABASE_URL}/rest/v1/rpc/ck_carregar_carrinhos", timeout=300,
                          headers={**cab_sb, "Content-Type": "application/json"}, json={"p_dados": dados})
        if not r.ok:
            sys.exit(f"Supabase: erro {r.status_code} ao carregar o app: {r.text[:300]}")
        print(f"App (tabela): {len(dados):,} carrinhos das últimas {APP_HORAS} h -> {r.json()}")


if __name__ == "__main__":
    atualizar_carrinhos()
