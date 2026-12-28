# checaDaBase

Verificador web de declarações em texto ou áudio baseado exclusivamente em **bases públicas oficiais do Brasil**, hospedado diretamente no **GitHub Pages** — **sem banco de dados e sem armazenamento de dados do usuário**.

Acesse: **[https://jornalistadiogenesluna.github.io/verificadordabase/](https://jornalistadiogenesluna.github.io/verificadordabase/)**

## Como Funciona

* **Entrada:** texto digitado/colado, voz ao vivo pelo microfone (`Web Speech API`, `pt-BR`) ou arquivo de áudio transcrito localmente no próprio navegador.
* **Verificação em tempo real (Read-Only):** o aplicativo consulta diretamente as APIs públicas oficiais via navegador, sem servidor intermediário e sem banco de dados:
  * **Banco Central do Brasil (SGS):** Taxa Selic, IPCA 12 meses, Dólar comercial, Salário Mínimo, PIB em valores correntes e Dívida Líquida/PIB.
  * **IBGE (SIDRA):** Taxa de Desocupação (PNAD Contínua — Brasil e por Estado), IPCA, População (Censo Demográfico — Brasil e por Estado), PIB trimestral, Rendimento Médio Real e Analfabetismo.
  * **Senado Federal (Dados Abertos):** conferência de senadores em exercício, partido e UF.
  * **Querido Diário (Open Knowledge Brasil):** busca em diários oficiais municipais.
* **Classificação objetiva (FENAJ & LAI):**
  * **Verdade:** desvio relativo $\le 5\%$.
  * **Impreciso:** desvio relativo entre $5\%$ e $30\%$.
  * **Falso:** desvio relativo $> 30\%$ ou contradição direta com o registro oficial.
  * **Não Verificável por Fonte Oficial:** ausência de registro aberto consultável automaticamente ou declaração sem parâmetro numérico verificável.
