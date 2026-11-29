# Локальные прогоны (среда разработки)

## Среда

- Ubuntu 24.04.5 LTS x86_64, 4 vCPU, 15 ГБ RAM, Docker Engine 29.8.2 (buildx 0.37.1), Python 3.13.16.
- Дата: 2026-10-15. Версии инструментов — как в README (k3s v1.36.5+k3s1, Helm v4.3.0, kubectl v1.36.5,
  k3d v5.9.0, SOPS 3.13.1, age 1.3.1, Trivy 0.75.0, БД Trivy от 2026-10-15T19:09:25Z).
- У облачной среды разработки есть особенности. Обходы для них задаются только параметрами `.env`,
  которые по умолчанию пустые ([`docs/decisions.md`](../decisions.md), D15):
  - хост на cgroup v1 — kubelet-флаг добавляется автоматически;
  - перехват TLS — `EXTRA_CA_BUNDLE`;
  - лимит Docker Hub — `DOCKERHUB_MIRROR`;
  - нет `CAP_SYS_RESOURCE` — `K3D_EXTRA_ARGS`;
  - закрыты get.helm.sh и блобы ghcr.io — helm 4.3.0 из `alpine/helm:4.3.0`,
    `K3D_IMAGE_TOOLS=rancher/k3d-tools:5.3.0`.

  Путь жюри без этих обходов проверен в GitHub Actions ([`github-actions.md`](github-actions.md)).
- Финальный прогон выполнен на чистом закоммиченном дереве: Git SHA `a6703daae18c` без пометки `-dirty`.

## Аудит после канарейки, SLO и портала — 2026-11-28/29, commits `81f6772` → `b7d7f6f`

Тот же порядок, что в финальном аудите ниже: новый пользователь ОС без `.local`, ключей и кэшей
проекта; свежий `git clone` ветки с GitHub; маршрут из README. Хост — облачная Ubuntu 24.04.5
(4 vCPU, 15 ГБ RAM, Docker 29.10.0, cgroup v1), особенности среды — только параметрами `.env` (D15),
образы Docker в кэше демона. Аудит шёл в две фазы: между ними найдено и исправлено замечание
(см. ниже), фаза B выполнена на исправленном коде после `git pull`.

| Шаг | Время | Результат |
|---|---|---|
| `make prereqs` (через sudo) / `make doctor` | 8 с / 1 с | предпосылки готовы; обязательные проверки пройдены, 1 предупреждение (cgroup v1) |
| `make up` с нуля | 3 мин 6 с | 67 задач Ansible без ошибок; v1 в слоте blue; в сводке — адрес портала |
| `make verify` / `make verify-security` | < 1 с / 6 с | 17/17 / 19/19 |
| `make release VERSION=v2` | 67 с | `promoted`; HTTP gate: 248 запросов, 0 ошибок, p95 4,6 мс |
| `make canary VERSION=v3` | 114 с | `promoted`: 10% — 40 из 401 запроса у кандидата, 50% — 207 из 415, 100% — 612 из 612; ошибок 0 |
| `make demo-canary-failure` | 42 с | `rolled_back` на шаге 10% через 7 с после смены веса (у кандидата 3 ошибки из 9 запросов); после снятия маршрута — 264 запроса, ни одного у кандидата |
| `git pull` + `make up` | 36 с | правило алерта и сводка обновлены, активный релиз прежний |
| `make demo-failure` | 38 с | `rolled_back`: 33,3% неуспешных на 21 запросе → возврат за 0,36 с, после возврата 88 запросов без ошибок |
| `make demo-not-ready` / `make demo-no-metrics` | 80 с / 28 с | `rejected` (candidate_not_ready) / `rejected` (metrics_unavailable) |
| `make demo-alert` | 59 с | pending 12,1 с → firing 42,2 с → Alertmanager 44,2 с → восстановление 48,8 с → resolved 57,8 с; уведомления «сработал» и «снят» — в ленте портала |
| `make rotate-secret` | 2 с | новый токен работает во всех pod, старый отклоняется |
| `make recover`, `make credentials`, `make status` | < 1 с | прерванных операций нет |
| повторный `make up` | 16 с | ключ, секреты и активный релиз прежние |
| `make ci` | 17 с | 6 стадий; pytest 27 и unittest 41 пройдены; Trivy: блокирующих 0, секретов 0 |
| `make test-e2e` | 13 мин 4 с | 19/19 — [`reports/e2e-summary-20261128T235409Z.md`](reports/e2e-summary-20261128T235409Z.md) |
| `git status` после всех команд | — | рабочее дерево чистое |

Найдено и исправлено по итогам фазы A (commit `b7d7f6f`):

- **ложная тревога при первичной установке.** Мониторинг поднимается раньше приложения, и при
  холодном `make up` синтетическая проба видела ещё не выпущенный API: critical-алерт
  `MtsApiSyntheticProbeFailing` срабатывал и уходил дежурным — это стало видно в ленте уведомлений
  портала. Теперь алерт требует, чтобы Prometheus хотя бы раз за сутки видел экземпляры `mts-api`.
  Новый тест promtool «первичная установка — алерта нет» старое правило не проходит. В фазе B
  `make demo-alert` и сценарий `alert` подтвердили, что настоящий сбой по-прежнему поднимает алерт;
- в сводке `make up` тире в строке `make verify` стояло на колонку левее остальных.

После аудита: при ранней остановке канарейки причина считалась с момента смены веса («на 132
запросах»), а итог шага — с начала окна оценки («9 из 81»). Теперь итог шага считается по тому же
окну, что и причина. На стенде аудита сценарии `canary`, `canary-rollback`, `canary-safe` пройдены
повторно, `make demo-canary-failure` печатает согласованные «на 132 запросах (у кандидата 3 из 9)» и
«кандидат обслужил 9 из 132».

## Финальный аудит — 2026-11-28, commit `189ef26`

Новый пользователь ОС без `.local`, ключей и кэшей проекта; свежий `git clone` с GitHub; маршрут из
README. Хост — та же облачная Ubuntu 24.04.5 (4 vCPU, 15 ГБ RAM, Docker 29.10.0, cgroup v1).
Особенности среды заданы только параметрами `.env` (D15). Образы Docker были в кэше демона.

| Шаг | Время | Результат |
|---|---|---|
| `make prereqs` (через sudo) | 11 с | пакеты на месте, пользователь добавлен в группу `docker` |
| `make doctor` | 1 с | обязательные проверки пройдены, 1 предупреждение (cgroup v1) |
| `make up` с нуля | 3 мин 4 с | 64 задачи Ansible без ошибок; v1 в слоте blue |
| `make verify` / `make verify-security` | < 1 с / 6 с | 14/14 / 17/17 |
| `make release VERSION=v2` | 66 с | `promoted`; HTTP gate: 245 запросов, 0 ошибок, p95 4,7 мс |
| `make demo-failure` | 40 с | `rolled_back`: 33,3% неуспешных на 21 запросе → возврат на green |
| `make demo-not-ready` | 73 с | `rejected` (candidate_not_ready), пользователи на v2 |
| `make demo-no-metrics` | 22 с | `rejected` (metrics_unavailable), Prometheus восстановлен |
| `make demo-alert` | 48 с | pending 8 с → firing 38,1 с → Alertmanager 40,2 с → восстановление 44,7 с → resolved 47,8 с |
| `make rotate-secret` | 2 с | новый токен работает во всех 4 pod, старый отклоняется |
| `make recover`, `make credentials`, `make status` | < 1 с | прерванных операций нет; учётные данные — только по явной команде |
| повторный `make up` | 14 с | ключ, секреты и активный релиз прежние; `changed=3`: чарты platform и observability применены заново, токен релизной учётной записи продлён |
| `make ci` | 16 с | 6 стадий; pytest 26 и unittest 18 пройдены; Trivy: блокирующих 0, секретов 0 |
| `make test-e2e` | 9 мин 14 с | 15/15 — [`reports/e2e-summary-20261128T144110Z.md`](reports/e2e-summary-20261128T144110Z.md) |
| `git status` после всех команд | — | рабочее дерево чистое: проект не оставляет файлов вне `.local` |

Что проверено дополнительно:

- стенд пережил перезапуск машины: `make verify` 14/14 примерно через минуту после старта Docker;
- в файлах и во всей истории Git нет ключей, kubeconfig, `.env` и открытых секретов;
- 30 Markdown-файлов без битых ссылок и якорей; все упомянутые цели `make` существуют;
- 6 диаграмм Mermaid рендерятся без ошибок (mermaid 11);
- версии в README совпадают с `infra/tools/tools.yml`, `versions.env` и lock-файлами;
- `trivy config` (HIGH/CRITICAL): 2 находки KSV-0056 — права `release-controller` на Service,
  Ingress и NetworkPolicy; это принятый риск ([`docs/security.md`](../security.md), раздел 4).

Найдено и исправлено по итогам аудита (commit `0f7d29e`): `make down PURGE=1` без `CONFIRM=yes`
успевал удалить кластер, registry и образы и только потом отказывался удалять секреты. Теперь отказ
происходит до любых удалений. Проверено на работающем стенде: кластер остался, `make verify` 14/14,
`make verify-security` 17/17. Ветка с `CONFIRM=yes` не менялась; в аудите до исправления она удалила
ключ, секреты и отчёты.

## Финальный приёмочный прогон `make test-e2e` — 2026-10-16 01:45–01:57 UTC

Команда: `make up && make test-e2e`, код возврата 0. Сценарии заняли 11 мин 15 с. Commit `a6703da`
сделан после независимой перепроверки: сценарии выполняются со строгим `set -e`, поэтому упавший
промежуточный шаг теперь тоже валит сценарий. Сводка —
[`reports/e2e-summary-20261016T014549Z.md`](reports/e2e-summary-20261016T014549Z.md).
Предыдущие полные прогоны тоже прошли 15/15: `697dc89` — дважды 2026-10-15, `e6bf26c` — 2026-10-16 00:28.

| сценарий | результат | время, с | доказательство |
|---|---|---|---|
| verify | passed | 1 | 14/14 проверок |
| idempotent-up | passed | 23 | отпечатки ключа, SOPS-файла и активного релиза не изменились |
| release (v2) | passed | 85 | [`reports/release-v2-20261016t014642z.md`](reports/release-v2-20261016t014642z.md) |
| not-ready | passed | 80 | [`reports/release-v3-notready-20261016t014756z.md`](reports/release-v3-notready-20261016t014756z.md) |
| not-ready-safe | passed | 1 | активна v2 |
| rollback | passed | 49 | [`reports/release-v3-faulty-20261016t014916z.md`](reports/release-v3-faulty-20261016t014916z.md) (+ [`.json`](reports/release-v3-faulty-20261016t014916z.json)) |
| rollback-safe | passed | 1 | активна v2 |
| interrupted | passed | 24 | [`reports/recovery-recover-20261016t015008z.md`](reports/recovery-recover-20261016t015008z.md): `traffic_restored_to_previous`, ingress подтвердил v2 |
| no-metrics | passed | 29 | [`reports/release-v3-nometrics-20261016t015031z.md`](reports/release-v3-nometrics-20261016t015031z.md) |
| alert | passed | 56 | [`reports/alert-demo-20261016t015043z.md`](reports/alert-demo-20261016t015043z.md) |
| rotation-chain | passed | 49 | [`reports/rotation-20261016t015138z.md`](reports/rotation-20261016t015138z.md), затем [`reports/release-v3-faulty-after-rotation-20261016t015159z.md`](reports/release-v3-faulty-after-rotation-20261016t015159z.md) |
| concurrency | passed | 73 | [`reports/release-v4-20261016t015244z.md`](reports/release-v4-20261016t015244z.md) (promoted); [`reports/release-v4-competing-20261016t015250z.md`](reports/release-v4-competing-20261016t015250z.md), [`reports/rotation-20261016t015245z.md`](reports/rotation-20261016t015245z.md) (оба `blocked`) |
| security | passed | 11 | 17/17 проверок |
| down-up | passed | 192 | `make down` + `make up` (образы в кэше Docker); [`reports/release-v1-20261016t015603z.md`](reports/release-v1-20261016t015603z.md) |
| verify-again | passed | 1 | 14/14 |

## Маршрут жюри вручную и «перезагрузка» — 2026-10-16, commit `e6bf26c`

Команды из README и [`docs/vm-guide.md`](../vm-guide.md) выполнялись по одной на стенде после
`make down` → `make up` (160 с):

| Команда | Время | Результат |
|---|---|---|
| `make verify` | < 1 с | 14/14 |
| `make release VERSION=v2` | 72 с | `promoted`; HTTP gate: 246 запросов, 0 ошибок, p95 5,9 мс |
| `make status` | 1 с | `[ACTIVE ] green версия=v2`, история решений |
| `make demo-failure` | 44 с | `rolled_back`: 31,8% неуспешных на 22 запросах → возврат, восстановление подтверждено |
| `make demo-not-ready` | 79 с | `rejected` (candidate_not_ready), пользователи на v2 |
| `make demo-no-metrics` | 30 с | `rejected` (metrics_unavailable), Prometheus восстановлен |
| `make demo-alert` | 57 с | pending 10 с → firing 41 с → Alertmanager 43 с → восстановление 47 с → resolved 57 с |
| `make rotate-secret` | 2 с | новый токен работает во всех pod, старый отклоняется |
| `make verify-security` | 7 с | 17/17 |
| `make credentials`, `make help` | < 1 с | учётные данные выводятся только по явной команде; справка — 21 строка |
| перезапуск Docker daemon (имитация перезагрузки ВМ) | 34 с до зелёного `verify` | контейнеры стенда поднялись сами (`restart: unless-stopped`), `make verify` 14/14, активная v2 сохранена; резервный слот с отклонённым релизом помечен «не использовать для ручного возврата» |

## Ключевые измерения (финальный прогон)

| Измерение | Значение | Источник |
|---|---|---|
| Холодный `make up` на чистом runner GitHub | 3 мин 17 с – 3 мин 40 с (Ubuntu 22.04/24.04, x86_64/arm64) | [`github-actions.md`](github-actions.md), [`compat.md`](compat.md) |
| `make up` после `make down` (образы в кэше) | 160–170 с | лог `make up`, сценарий down-up |
| Повторный `make up` на работающем стенде | 20 с; ключ, секреты и активный релиз прежние | idempotent-up |
| Релиз с полным CI (`make release`) | 72–85 с, из них решение контроллера 56–57 с | release |
| Развёртывание → готовность кандидата | 6–7 с | `durations` отчётов |
| Переключение → новый релиз на ingress | 0,6–0,7 с | `cutover_observed` |
| Окно post-deploy (успешный релиз) | 30 с, 245–246 запросов, 0 ошибок, p95 6–7 мс | `post_deploy_http` |
| Ошибки прежнего релиза в окне ±2 с вокруг переключения | 0 из 37 запросов | `switch_impact` |
| Обнаружение дефекта после переключения | ранняя остановка: 21–22 запроса, 32–33% HTTP 500 | `post_deploy_http` откатов |
| Возврат трафика → прежний релиз на ingress | 0,4–0,5 с | `rollback.seconds_to_cutback` |
| Проверка восстановления после отката | 85–88 запросов, 0 ошибок | `rollback.verification` |
| Полное время неудачного релиза до `rolled_back` | 28–32 с от старта контроллера | `durations.total` |
| Отклонение неготового кандидата | 62 с (progressDeadlineSeconds 60 с) | not-ready |
| Отклонение без метрик | 9 с от старта контроллера | no-metrics |
| Алерт: сбой → pending → firing → Alertmanager → восстановление → resolved | 0 → 2–10 с → 32–39 с → 35–41 с → 40–46 с → 43–55 с | alert-demo (два последних прогона) |
| Ротация с перекрытием (4 pod, 2 слота) | 2–3 с | rotation |
| Пиковая память хоста за `make up` + 15 сценариев | 2,2 ГиБ (`free`, вместе с ≈ 0,8 ГиБ фоновой нагрузки среды) | [`compat.md`](compat.md), прогон Ubuntu 26.04 |
| Место на диске после полного прогона | ≈ 9 ГБ: образы 2,4 ГБ, тома k3d 3,3 ГБ, кэш сборки 0,7 ГБ, `.local` 2,4 ГБ | `docker system df`, `du` |
| Потребление стенда в покое | узел k3d 1,63 ГиБ RAM / ~0,16 vCPU; registry 35 МиБ | `docker stats` |
| Образ приложения | 29 МБ сжатых слоёв, ≈ 122 МБ распакованный | `docker image inspect` |

Числа получены в одном прогоне на одной машине. Это не статистика и не SLA, а порядок величин.
В первом развёртывании (`release-v1-…`) `switch_impact` показывает ошибки «до переключения». Это
ответы 404, полученные до появления маршрута к API; так отмечено и в самом отчёте.

## Отдельные проверки во время разработки

| Проверка | Результат |
|---|---|
| `make verify-security` | 17/17: PSA restricted; automount=false; securityContext; uid=10001; `touch /app/probe` → Read-only file system; CapEff=0; токен SA не смонтирован; из pod приложения DNS работает, TCP к API-серверу — отказ; pod из чужого namespace → отказ, через ingress → 200; RBAC deploy SA (update deployments — yes; secrets в kube-system, nodes, clusterroles, pods/exec — no); secrets-encryption Enabled; хеш токена 0 раз открытым текстом в `state.db`, 84 записи `k8s:enc:aescbc:v1:` |
| Trivy: `python:3.13-slim-trixie` против `python:3.13-alpine3.24` | 166 находок (44 HIGH без исправления, 52 МБ) против 1 MEDIUM (29 МБ) — выбрана Alpine |
| Прерванный `helm upgrade` (завершение, подобное SIGKILL) | При следующем запуске просроченная Lease (блокировка стенда в кластере) перехвачена, операция помечена `interrupted`, ревизия `pending-upgrade` откатана к 7, релиз `promoted` |
| `promtool test rules` | SUCCESS (6 групп) |
| unit-тесты | pytest 26 passed; unittest 17 OK (позже добавлен 18-й — отчёт о релизе) |

## Ошибки, найденные приёмочными сценариями и исправленные

| Найдено | Исправление | Перепроверка |
|---|---|---|
| Повторный `make up` при активной v4 перевыпускал начальную v1 | `--if-absent`: начальная версия выпускается, только если нет здорового активного релиза | idempotent-up passed |
| Прерванный `helm upgrade` блокировал следующие релизы (`another operation in progress`) | Снятие `pending-*` под общей блокировкой (`_unstick_helm`) | ручной сценарий + interrupted |
| SIGTERM не освобождал Lease | SIGTERM обрабатывается так же, как Ctrl+C | interrupted passed |
| Метрики отката снимались до scrape и попадали в причину решения | Доказательства по метрикам снимаются после возврата трафика | rollback passed |
| Grafana 13 завершалась с OOMKilled (лимит 384 МиБ) при входе пользователя и открытии дашборда. Найдено, когда снимали скриншот в браузере | Лимит 1 ГиБ, request 192 МиБ (`observability/values.yaml`); применено через `make up` (44 с) | 0 перезапусков; пик working set 378 МиБ; [`grafana-dashboard.png`](grafana-dashboard.png) |

## Снимки

- [`grafana-dashboard.png`](grafana-dashboard.png) — дашборд после `make release VERSION=v6` и
  `make demo-failure`: трафик переключается между слотами, у неудачного кандидата (green) доля 5xx
  ≈ 15%, трафик возвращён.
- [`prometheus-targets.png`](prometheus-targets.png) — все scrape targets в состоянии `up` (снимок
  верхней части страницы).
