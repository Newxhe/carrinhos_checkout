# Carrinhos checkout

Extrai do MHA o Relatório de Separação Analítica (Agente 000019), mantém uma base acumulada
e gera a base do app de checkout de carrinhos no Storage do Supabase.

| Arquivo no Storage | Conteúdo |
|---|---|
| `relatorios/checkout/separacao_analitica.parquet` | base acumulada, uma linha por item (45 dias) |
| `relatorios/checkout/carrinhos_oc.parquet` | base do app, uma linha por carrinho de OC com **fim da separação** |

Depende de `relatorios/oc_data/oc_data.parquet`, atualizado pelo `oc_por_data` (repositório `extracoes_mha`).

## Atualização
- Roda de hora em hora (minuto 20 UTC) e pelo botão **Run workflow** em *Actions*.
- Incremental: extrai a partir da data da última atualização da base (ou da OC aberta mais antiga
  dos últimos 3 dias), dropa a base a partir dessa data e entra a extração nova.

## Secrets (Settings > Secrets and variables > Actions)
`MHA_USUARIO`, `MHA_SENHA`, `SUPABASE_SERVICE_KEY`

## Rodar no PC
```
pip install -r requirements.txt
python -m playwright install chromium
python extracao_carrinhos_checkout.py
```
(com as variáveis de ambiente acima definidas, ou preenchendo no topo do script — sem subir a senha)
