PROJECT: Crypto Arbitrage System

OWNER: JL

START DATE: 2026-02-07



========================================

AKTUÁLNÍ STAV (SNAPSHOT)

========================================

DATE: 2026-02-07

PHASE: Validace (Level 0 + Level 1)

STATUS: Dlouhodobé testování (hodiny → dny)



BĚŽÍCÍ BOTI:

\- arb\_master\_auto.py  (PAPER, automatický výběr tokenů, BINANCE + MEXC)

\- l1\_probe.py         (POUZE MĚŘENÍ, TRI + XEX ticker probe)



PROSTŘEDÍ:

\- OS: Windows

\- Python: 3.14.x

\- venv: ANO

\- Připojené burzy: Binance (spot), MEXC (spot)

\- Kapitál (paper): ~1000 USDT na burzu



========================================

ARCHITEKTURA (AKTUÁLNÍ)

========================================

Level 0: Runtime / logování / stabilita        \[OK]

Level 1: L1 ticker probe (TRI, XEX)            \[OK]

Level 2: L2 order book scanner                 \[PLÁNOVÁNO]

Level 3: Selector (rule-based)                 \[PLÁNOVÁNO]

Level 4: Executor (paper / live)               \[PLÁNOVÁNO]



========================================

KLÍČOVÁ ZJIŠTĚNÍ (NA ZÁKLADĚ DAT)

========================================

\- TRI (ticker-based) je na Binance převážně negativní

\- TRI na MEXC vykazuje vzácné pozitivní špičky (např. BDX), krátkého trvání

\- XEX (Binance ↔ MEXC) ticker arbitráž je blízká nule nebo negativní

\- Poplatky NEJSOU zahrnuty v L1 probe → reálný edge by byl ještě horší

\- Manuálně ziskové obchody pravděpodobně vznikají ze struktury

&nbsp; order booku (L2), nikoli z tickerových rozdílů (L1)



========================================

ROZHODNUTÍ (NEMĚNNÁ)

========================================

\- Výběr tokenů je plně automatický (žádné manuální seznamy)

\- L1 ticker data slouží k ověření reality trhu, ne k exekuci

\- Žádné AI, dokud neexistuje plně funkční rule-based systém

\- Nutné dlouhodobé testování (hodiny až dny, ne minuty)

\- Další smysluplný edge se s vysokou pravděpodobností nachází v L2,

&nbsp; nikoli v L1



========================================

OTEVŘENÉ OTÁZKY

========================================

\- Které tokeny vykazují opakující se strukturální nerovnováhu v order booku?

\- Je INTRA-L2 (jedna burza) perspektivnější než XEX-L2 jako první krok?

\- Jaká vzorkovací frekvence je pro L2 dostatečná bez rizika rate-limitů?



========================================

DENNÍ LOG

========================================



\[2026-02-07]

\- Implementován a opraven L1 ticker probe (TRI + XEX)

\- Ověřeno na live datech, že L1 ticker arbitráž je převážně negativní

\- Potvrzena stabilita systému (venv, ccxt, dlouhodobé běhy)

\- Oba boti běží souběžně pro dlouhodobé pozorování

\- Přidány řídicí skripty START\_ALL.bat a STOP\_ALL.bat pro kontrolované

&nbsp; spuštění a ukončení běhu

\- Potvrzen režim: během sběru dat se do běhu nijak nezasahuje

\- DALŠÍ KROK: nechat oba boty běžet hodiny až dny a sbírat důkazy

&nbsp; před návrhem L2 order book scanneru

