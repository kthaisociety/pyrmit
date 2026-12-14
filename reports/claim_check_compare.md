# The claim check's decision model

- check: 8ec0c096ce10
- A candidate wins when, on validation and as the worse of 2 runs, it does better than the current check: catching at least 90% of the real errors beats catching less; at or above it, fewer false flags win, below it a larger caught share; the thresholds are picked on tuning the same way. It must judge everything, flag at most 25% of what should pass and take at most 2 s per answer (median). Agreement and cases right are for reading only.

## Validation

| Run | Model | supported_at | needs_source_at | Real errors caught | False flags | Seconds median | Seconds max | Calls | Not checked | Agreement (reading only) | Cases right (reading only) | Wins |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| current check | typesafe/jev-1.14 | 0.5 | 0.5 | 78% (57/73) | 4% (4/100) | 0.3 | 1.1 | 12.8 | 0 (0 answers failed) | 83% (80/96) | 95% (73/77) |  |
| Jev 1.14 | typesafe/jev-1.14 | 0.65 | 0.25 | 86% (63/73) | 7% (7/100) | 0.3 | 1.3 | 12.8 | 0 (0 answers failed) | 86% (83/96) | 95% (73/77) | yes |
| GPT-6 Luna Decisions | openai/gpt-6-luna-decisions | 0.9 | 0.4 | 89% (62/70) | 22% (22/100) | 0.6 | 1.4 | 12.8 | 3 (0 answers failed) | 82% (77/94) | 83% (63/76) | no: not_checked |
| Solar Decide Flash | upstage/solar-decide-flash | 0.95 | 0.65 | 94% (61/65) | 70% (64/92) | 1.9 | 5.4 | 12.8 | 19 (0 answers failed) | 55% (48/87) | 59% (41/70) | no: not_checked, false_flags |

## Tuning

| Candidate | supported_at | needs_source_at | Real errors caught | False flags | Every real error |
|---|---|---|---|---|---|
| Jev 1.14 | 0.65 | 0.25 | 90% (131/145) | 9% (25/273) | no |
| GPT-6 Luna Decisions | 0.9 | 0.4 | 90% (127/141) | 30% (80/271) | no |
| Solar Decide Flash | 0.95 | 0.65 | 91% (125/137) | 46% (114/249) | no |

- GPT-6 Luna Decisions: the second referee (openai/gpt-6-luna) is of its family, so its agreement may be flattered; the rule never reads agreement.

## Stopped

- d1.3-ultra (typesafe/d1.3-ultra): typesafe/d1.3-ultra: Client error '400 Bad Request' for url 'https://openrouter.ai/api/v1/systemone'
For more information check: https://developer.mozilla.org/en-US/docs/Web/HTTP/Status/400: Model typesafe/d1.3-ultra does not exist

## Real errors still missed by the Jev 1.14

| Kind | Id | Text |
|---|---|---|
| uncited | kungsgatan-pabyggnad:pin | Kommunen prövar bland annat planöverensstämmelse och kulturmiljöhänsyn; kontrollera även med Länsstyrelsen om vattenskyddsföreskrifter eller fornlämningen berörs |
| cited | dalbysaby-bastu:pin | För dispens krävs ett särskilt skäl. Exempel är att platsen redan ingår i en etablerad tomtplats eller är väl avskild från stranden. Att bastun är privat eller bekvämare just vid vattnet räcker inte i sig; en bastu behöver normalt inte ligga vid vatten för sin funktion |
| cited | dalbysaby-bastu:address | Skicka en situationsplan med bastuns tänkta placering och kontakta miljöförvaltningen om strandskyddet; stäm också av bygglov och eventuell anmälan med bygglovsenheten |
| cited | falhagen-fasad:address | Uppsala kommun anger att fasadändring på flerbostadshus mot allmän plats inom detaljplan kräver bygglov, och att särskilt värdefulla byggnader eller områden kan omfattas även annars |
| cited | falhagen-fasad:address | Räkna med att söka bygglov innan arbetet påbörjas. Uppsala kommun har en ansökningssida för bland annat fasadändring |
| uncited | librobak-bostader:pin | Fastigheten Uppsala Librobäck 19:7 ligger helt inom detaljplanen *Librobäck industriområde* och är planlagd för industri, så bostäder måste prövas mot planens bestämmelser innan det går att säga om de kan godkännas |
| uncited | librobak-bostader:pin | Detaljplanen gäller för hela fastigheten, med markanvändningen |
| cited | librobak-bostader:address | Be Uppsala kommuns stadsbyggnadsförvaltning bekräfta vilken fastighetsbeteckning och detaljplan som gäller för just Ullforsgatan 5E. Kommunens sida anger kontaktcenter på 018-727 00 00 och stadsbyggnadsforvaltningen@uppsala.se |
| uncited | slassbo-nytt-hus:pin | Om förhandsbeskedet är positivt söker du bygglov för husets utformning |
| number | general-07:general#5:number | Det krävs normalt inte bygglov för att inreda ytterligare en bostad i ett enbostadshus. Bygglov krävs dock i vissa särskilt värdefulla byggnader eller områden. PBL 9 kap. 25 och 37 §§ |

Make live: Jev 1.14 (typesafe/jev-1.14, supported_at=0.65, needs_source_at=0.25), as the CheckOptions default.
