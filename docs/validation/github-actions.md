# Прогоны GitHub Actions

Независимая проверка на чистой ВМ GitHub Actions (GitHub-hosted runner `ubuntu-24.04`) с полным
доступом в интернет. Это тот же путь, который пройдёт жюри по README: `make doctor` → `make up`.
Ограничения и обходы среды разработки здесь не действуют.
Репозиторий: https://github.com/ivanroj/MTS_DEVOPS_TASK, workflow `.github/workflows/ci.yml`.
Раньше репозиторий принадлежал аккаунту `mitrcik`, поэтому образы прогонов ниже опубликованы как
`ghcr.io/mitrcik/…`; новые сборки публикуются под текущим владельцем (`ghcr.io/${GITHUB_REPOSITORY,,}`).

## Прогон #1 — commit `da258dd`, событие `push`, ветка `claude/friendly-ride-7k6cyd`

Run: https://github.com/ivanroj/MTS_DEVOPS_TASK/actions/runs/38818148796

| Job | Результат | Время | Что доказано |
|---|---|---|---|
| `checks` (lint · unit-тесты · проверка конфигурации) | ✅ success | 1 мин 06 с | `make tools` скачал **все** инструменты с официальных адресов (в т.ч. Helm с get.helm.sh) и проверил закреплённые sha256. Пройдены: ruff, yamllint, shellcheck, поиск секретов (104 файла, 0 нарушений), pytest 26, unittest gate 17, helm lint + схемы, promtool check/test, amtool |
| `image` (сборка · Trivy · публикация) | ✅ success | 1 мин 16 с | Сборка, Trivy, политика, публикация в GHCR: `ghcr.io/mitrcik/mts_devops_task/mts-api@sha256:be85f06129d9d6881b5acdc39387725312133f7b836a4f5846013a1b9802a4b9`. Публикация через `GITHUB_TOKEN`; право `packages: write` есть только у этого job |
| `e2e` (одноразовый k3d в runner) | ✅ success | 12 мин 27 с | `make doctor` 2 с; **`make up` с нуля — 3 мин 21 с**; 14 приёмочных сценариев — 9 мин; `make down` 3 с |
| `deploy` (CD на постоянный стенд) | ⏭ skipped | — | Ветка не `main`, и не заданы `vars.DEPLOY_HOST` и secrets. Доставка на постоянный стенд **не выполнялась** |

Сценарии e2e на runner (по логу job; отчёты сохранены в артефакте `e2e-reports`):

| сценарий | результат | время, с |
|---|---|---|
| verify — чистый стенд: API через ingress, Grafana, Prometheus targets | passed | 0 |
| idempotent-up — повторный make up не меняет ключ, секреты и активный релиз | passed | 16 |
| release — v2: неактивный слот → проверки → переключение → promoted | passed | 65 |
| not-ready — кандидат не Ready → rejected до переключения | passed | 73 |
| not-ready-safe — пользователи по-прежнему на v2 | passed | 1 |
| rollback — дефект после переключения → автоматический возврат | passed | 41 |
| rollback-safe — после возврата пользователи на v2 | passed | 0 |
| no-metrics — Prometheus недоступен → gate не даёт ложного успеха | passed | 24 |
| alert — реальный сбой → firing → восстановление → resolved | passed | 58 |
| rotation-chain — ротация → неудачный релиз → откат: новый токен работает, старый отклонён | passed | 44 |
| concurrency — конкурирующие ротация и релиз блокируются | passed | 72 |
| security — non-root, RO FS, NetworkPolicy, RBAC, шифрование Secret | passed | 6 |
| down-up — make down удаляет только стенд; повторный make up | passed | 138 |
| verify-again — проверка после пересоздания | passed | 0 |

Примечание: в прогоне #1 ещё не было сценария `interrupted` и исправления `--if-absent`. Их добавили
позже по итогам локального прогона (см. [`local-e2e.md`](local-e2e.md)).

## Прогон #2 — commit `6453a7b` (добавлен сценарий `interrupted`, исправление `--if-absent`)

Run: https://github.com/ivanroj/MTS_DEVOPS_TASK/actions/runs/38819507850

| Job | Результат | Примечание |
|---|---|---|
| `checks` | ✅ success | 1 мин |
| `image` | ✅ success | публикация в GHCR |
| `e2e` | ❌ failure | `make up` с нуля — 3 мин 25 с (Docker 28.0.4 на runner); **14 из 15 сценариев passed**, упал `interrupted` (17 с) |
| `deploy` | ⏭ skipped | не `main` |

Разбор. Локально сценарий проходил, а на более быстром runner — нет. Логи сценария лежат в
артефакте `e2e-reports`. Из среды разработки его скачать нельзя: политика сети закрывает
blob-хранилище. Поэтому причину установили анализом кода, а не по логу.

Наиболее вероятная причина — гонка (race condition). `bgctl recover` переключал Service и сразу
завершался. Следующая проверка обращалась к ingress раньше, чем Traefik применял новые endpoints
(~0,5 с), и получала ответ прерванного релиза.

Исправление:

- `recover` подтверждает восстановление на пользовательском пути: ждёт, пока ingress 5 раз подряд
  отдаст release id последнего подтверждённого релиза. Иначе команда завершается ошибкой;
- `e2e.sh` при падении сценария выводит хвост его лога в общий лог CI.

Повторная проверка — прогон #3 (ниже): все 15 сценариев прошли, в том числе `interrupted`. Это
согласуется с исправлением, но один зелёный прогон не доказывает исходную гипотезу о причине.

## Прогон #3 — commit `e6a19d1` (recover ждёт переключения на ingress) — все jobs зелёные

Run: https://github.com/ivanroj/MTS_DEVOPS_TASK/actions/runs/38822012480

| Job | Результат | Время | Что доказано |
|---|---|---|---|
| `checks` | ✅ success | 1 мин 03 с | инструменты по sha256, lint, unit-тесты, проверка конфигурации |
| `image` | ✅ success | 1 мин 05 с | сборка, Trivy, политика, публикация: `ghcr.io/mitrcik/mts_devops_task/mts-api@sha256:282c0ca03d56db23e89e063c93632fe5f5edff99e7c063c29b33ea750548e31c` |
| `e2e` | ✅ success | 13 мин 03 с | `make doctor` 2 с; **`make up` с нуля — 3 мин 23 с** (Ansible: ok=62 changed=28 failed=0); **15 из 15 сценариев passed** — 9 мин 28 с; `make down` 2 с |
| `deploy` | ⏭ skipped | — | Ветка не `main`. Доставка на постоянный стенд **не выполнялась** |

Хост runner: Ubuntu 24.04.5 LTS, 4 vCPU, 15 ГБ RAM, Docker 28.0.4. Сценарии (по логу job; отчёты —
в артефакте `e2e-reports`):

| сценарий | результат | время, с |
|---|---|---|
| verify | passed | 0 |
| idempotent-up | passed | 16 |
| release (v2) | passed | 65 |
| not-ready | passed | 73 |
| not-ready-safe | passed | 1 |
| rollback | passed | 41 |
| rollback-safe | passed | 1 |
| interrupted | passed | 26 |
| no-metrics | passed | 25 |
| alert | passed | 56 |
| rotation-chain | passed | 44 |
| concurrency | passed | 67 |
| security | passed | 7 |
| down-up | passed | 146 |
| verify-again | passed | 0 |

## Последующие прогоны `ci`

| Run | Commit | Результат |
|---|---|---|
| [#6](https://github.com/ivanroj/MTS_DEVOPS_TASK/actions/runs/38826353059) | `4d8a0ff` (make prereqs, arm64, лицензия) | ✅ checks, image, e2e |
| [#9](https://github.com/ivanroj/MTS_DEVOPS_TASK/actions/runs/38827448057) | `e6bf26c` (инструкция для ВМ, исправления compat) | ✅ checks, image, e2e |
| [#10](https://github.com/ivanroj/MTS_DEVOPS_TASK/actions/runs/38830873465) | `18eb57e` (документация) | ✅ checks, image, e2e |
| [#11](https://github.com/ivanroj/MTS_DEVOPS_TASK/actions/runs/38836825455) | `a6703da` (исправления по независимой перепроверке, строгий e2e) | ✅ checks, image, e2e |

После канарейки, SLO и портала job `e2e` гоняет все 19 сценариев на чистом `ubuntu-24.04`:

| Run | Commit | Результат |
|---|---|---|
| #31 | `49efe68` (канарейка) | ✅ checks, image, e2e 19/19 |
| #32 | `e478d85` (SLO и бюджет ошибок) | ✅ checks, image, e2e 19/19 |
| #33 | `413078a` (портал релизов) | ✅ checks, image, e2e 19/19 |
| #34 | `81f6772` (документация) | ✅ checks, image, e2e 19/19 |
| #35 | `b7d7f6f` (алерт пробы при первичной установке) | ✅ checks, image, e2e 19/19 |
| #36 | `dea9f3d`, ветка `claude/friendly-ride-7k6cyd` | ✅ checks, image, e2e 19/19 |
| [#37](https://github.com/ivanroj/MTS_DEVOPS_TASK/actions/runs/46206158018) | `dea9f3d`, ветка `main` | ✅ checks, e2e 19/19; ❌ image: публикация в GHCR — `unknown blob` |

**#37.** Один и тот же коммит был запушен в ветку и в `main` с разницей в пару минут. Прогоны #36 и
#37 одновременно публиковали одни и те же слои образа в один пакет GHCR, и registry ответил одному
из них `unknown blob`. Кроме того, шаг публикации не показал эту ошибку: без `pipefail` код возврата
`scripts/ci.sh push` терялся в конвейере `| tail -1`, и шаг упал дальше на непонятном
`cp: cannot stat ''`. Исправлено: `scripts/ci.sh push` повторяет `docker push` до трёх раз с паузой
(push идемпотентен, digest считается после), а шаг публикации выполняется с `set -o pipefail`.

GitHub отменил ожидавшие запуска прогоны #7 и #8 как устаревшие: в группе concurrency ждёт только
самый новый прогон. Совместимость с другими версиями Ubuntu и arm64 — в [`compat.md`](compat.md).

## Итог по runner GitHub

Путь жюри (`git clone` → `cd` → `make up`) проверен на чистом `ubuntu-24.04` без обходов среды
разработки. Холодный `make up` занял 3 мин 21 с, 3 мин 25 с и 3 мин 23 с (прогоны #1–#3). В прогонах
#3, #6, #9, #10 и #11 прошли все 15 приёмочных сценариев. Job `deploy` (CD на постоянный стенд) не
выполнялся ни разу, потому что нет хоста. Статус — «настроено, не проверено».
