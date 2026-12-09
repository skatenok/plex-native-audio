# 🎬 Plex Native Audio — родная аудиодорожка и русские субтитры в Plex

Сервис для Plex Media Server: находит фильмы и сериалы, определяет язык
оригинала, выбирает аудиодорожку на этом языке и русские субтитры Full.
Если субтитров нет — скачивает их на OpenSubtitles. Всё управляется через
простой веб-интерфейс, есть dry-run и ручное применение изменений.

- 🐳 Готовый образ: [`skatenok/plex-native-audio`](https://hub.docker.com/repository/docker/skatenok/plex-native-audio/general)
- 📦 Теги: `latest`, `0.3.38`
- 💻 Исходники: [github.com/skatenok/plex-native-audio](https://github.com/skatenok/plex-native-audio)

Образ собран на Alpine Linux в два этапа. Внутри есть `ffmpeg` для проверки
встроенных субтитров, поэтому локально образ занимает ~75 МБ.

## Возможности

- 🎧 Определение оригинального языка: TMDB `original_language`, затем страна
  производства, затем теги `Country` из Plex.
- 🌍 Режим фиксированного языка аудио: например, всегда `ru` или `ja`.
- ⚙️ Настраиваемый приоритет аудиодорожек: каналы, default, битрейт, кодек,
  Atmos, текущий выбор, порядок в файле.
- 🔞 Предпочтение дорожек `18+` / `uncensored` / `explicit` — уже выбранная
  такая дорожка не заменяется обычной.
- 🎬 Выбор русских субтитров **Full**: `forced` отбрасывается, SDH
  понижается в приоритете, SRT/ASS предпочтительнее PGS/VOBSUB.
- 🏷 Субтитры с языком `Unknown` (обычно внешние) считаются правильными и
  не скачиваются повторно.
- ⬇️ Поиск и скачивание субтитров на OpenSubtitles с учётом moviehash.
- 📁 Запись субтитров рядом с видео (`.ru.srt`) или загрузка через API Plex.
- 🖥 Веб-интерфейс: настройки, сканирование, список изменений, сезоны,
  чекбоксы «применить» и «исключить», ручное применение, ошибки.
- 🗂 Сезоны сериалов свёрнуты и раскрываются по клику; если у всех серий
  изменения одинаковые, они показываются и в строке сезона.
- ✅ Уже применённые и явно исключённые тайтлы запоминаются в SQLite и
  повторно не сканируются.
- 🚫 Сканирование не запускается при старте контейнера: только по кнопке
  или через заданный интервал.
- 🧪 Dry-run, подробные логи `PLAN`/`APPLIED`, отчёт `report`.
- 🌐 SOCKS5 только для TMDB/OpenSubtitles; Plex всегда напрямую.
- 🐳 Небольшой Docker-образ, non-root процесс, `PUID`/`PGID`.

## Требования

- **Plex Media Server** и токен `X-Plex-Token`.
- **TMDB API** — ключ v3 или Read Access Token v4.
- **OpenSubtitles** — API key и аккаунт (нужен для скачивания).
- **Вариант 1:** Python 3.12+.
- **Варианты 2 и 3:** Docker 20.10+ и Docker Compose v2.
- Plex Pass **не нужен**.

---

## Вариант 1. Запуск без Docker

```bash
python -m venv .venv

# Linux / macOS
source .venv/bin/activate
# Windows (PowerShell)
# .venv\Scripts\activate

pip install -r requirements.txt

cp .env.example .env      # Windows: copy .env.example .env
# откройте .env и заполните PLEX_URL, PLEX_TOKEN, TMDB_TOKEN, OpenSubtitles
```

Запуск веб-интерфейса:

```bash
python -m app webui
```

Откройте <http://127.0.0.1:8099/>.

Или фоновый режим со сканированием по интервалу:

```bash
python -m app daemon
```

Приложение читает `.env` из текущей папки; переменные системы имеют приоритет.
Локальные пути по умолчанию:

- `config/state.db` — кэш TMDB, история, обработанные тайтлы;
- `config/ui-settings.yaml` — настройки из веб-интерфейса;
- `config/config.yaml` — необязательный файл настроек (маппинги путей и т.п.).

Для записи субтитров рядом с видео добавьте в `config/config.yaml`:

```yaml
paths:
  mappings:
    - from: "M:\\Media"
      to: "/mnt/media"
```

Dry-run из командной строки:

```bash
python -m app scan --dry-run
```

## Вариант 2. Сборка и запуск через Dockerfile

Соберите образ из исходников:

```bash
docker build -t plex-native-audio:latest .
```

Запустите контейнер:

```bash
docker run -d \
  --name plex-native-audio \
  --restart unless-stopped \
  --env-file .env \
  -p 8099:8099 \
  -v "$PWD/config:/config" \
  -v "/mnt/media:/media" \
  plex-native-audio:latest
```

Windows PowerShell:

```powershell
docker run -d --name plex-native-audio --restart unless-stopped `
  --env-file .env -p 8099:8099 `
  -v "${PWD}\config:/config" `
  -v "M:\Media:/media" `
  plex-native-audio:latest
```

Важно:

- `/config` должен быть записываемым. Entrypoint выставляет владельца по
  `PUID`/`PGID` (по умолчанию `1000:1000`) и сбрасывает права;
- `MEDIA_PATH` и `paths.mappings` должны указывать на одну и ту же библиотеку;
- без маппинга субтитры загружаются через API Plex, а не пишутся рядом с видео.

Логи:

```bash
docker logs -f plex-native-audio
```

Сборка сразу под amd64 и arm64:

```bash
docker buildx build --platform linux/amd64,linux/arm64 \
  -t skatenok/plex-native-audio:latest --push .
```

## Вариант 3. docker-compose с образом из Docker Hub

Собирать ничего не нужно — используется готовый образ
[`skatenok/plex-native-audio:latest`](https://hub.docker.com/repository/docker/skatenok/plex-native-audio/general).

```bash
cp .env.example .env      # Windows: copy .env.example .env
# заполните PLEX_URL, PLEX_TOKEN, TMDB_TOKEN, OpenSubtitles
# при необходимости MEDIA_PATH и CONFIG_DIR

docker compose pull
docker compose up -d
docker compose logs -f
```

Откройте `http://<ip-хоста>:8099/`.

Обязательные переменные: `PLEX_URL` и `PLEX_TOKEN`. `TMDB_TOKEN` рекомендуется.
Все остальные — опциональные, у них есть значения по умолчанию.

Что делает `docker-compose.yml`:

- запускает `skatenok/plex-native-audio:latest`;
- передаёт переменные из `.env`;
- монтирует `CONFIG_DIR` в `/config` и `MEDIA_PATH` в `/media`;
- публикует порт `WEBUI_PORT` (по умолчанию 8099);
- включает автоперезапуск и `PUID`/`PGID`.

Если в `.env` не указан `DOCKERHUB_USER`, Compose может собрать образ локально
из-за секции `build`. Поэтому сначала выполните `docker compose pull`.

Обновление:

```bash
docker compose pull
docker compose up -d
```

> Образ опубликован под `linux/amd64`. Для ARM (Raspberry Pi, часть NAS)
> пересоберите мультиарх-образ командой из варианта 2.

---

## Первичная настройка

### Plex token

Нужен `X-Plex-Token`:

<https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/>

```env
PLEX_URL=http://192.168.1.10:32400
PLEX_TOKEN=xxxxxxxxxxxxxxxxxxxx
```

### TMDB

Бесплатный ключ: <https://www.themoviedb.org/settings/api>.
Подходит v3 API Key (32 hex-символа) или v4 Read Access Token.

```env
TMDB_TOKEN=...
```

Без TMDB приложение работает только по тегам `Country` из Plex — для сериалов
это заметно менее точно.

### OpenSubtitles

1. Зарегистрироваться на <https://www.opensubtitles.com>.
2. Профиль → **API consumers** → создать ключ.
3. Указать логин и пароль — скачивание требует авторизации.

```env
OPENSUBTITLES_API_KEY=...
OPENSUBTITLES_USERNAME=...
OPENSUBTITLES_PASSWORD=...
```

Бесплатный аккаунт имеет суточный лимит скачиваний (обычно 5–10), VIP — больше.
Приложение делает retry на 429 и не пытается скачивать один тайтл чаще раза
в 7 дней (`subtitles.cooldown_days`).

### Пути к медиа

Plex отдаёт пути так, как их видит сервер, например `M:\Media\Movies\Dune.mkv`.
Внутри контейнера это `/media/...`, поэтому нужны два маппинга:

| Уровень | Пример | Кто использует |
|---|---|---|
| Docker volume | `M:\Media` → `/media` | Docker |
| `paths.mappings` | `from: "M:\\Media"`, `to: /media` | приложение |
| Путь из Plex | `M:\Media\Movies\Dune.mkv` | Plex API |

```yaml
# config/config.yaml
paths:
  mappings:
    - from: "M:\\Media"
      to: /media
```

`.env`:

```env
MEDIA_PATH=M:\Media
CONFIG_DIR=./config
```

Если маппинга нет или файл не найден, приложение загрузит субтитры через API
Plex, а не будет писать в неизвестную папку.

### Веб-интерфейс

```env
WEBUI_ENABLED=true
WEBUI_PORT=8099
# необязательный Basic-auth пароль, логин любой
WEBUI_PASSWORD=
```

Открыть `http://<ip-хоста>:8099/`.

В интерфейсе:

1. проверьте настройки и нажмите **«Сохранить настройки»**;
2. **«Сканировать сейчас»** — построит список изменений;
3. авто-применение по умолчанию **выключено**;
4. снимите галочки с ненужных тайтлов;
5. отметьте правой галочкой **«Исключить»** те, которые больше не нужно
   сканировать;
6. нажмите **«Применить изменения (N)»**.

В настройках также задаётся **кулдаун OpenSubtitles** в днях.
Значение `0` отключает кулдаун: приложение будет пробовать OpenSubtitles
при каждом скане. Кулдаун не блокирует резервный поиск через Plex. Переключатель **«Если OpenSubtitles не сработал, искать
субтитры через Plex»** включает резервный поиск через Plex (как в ручном меню,
нужен Plex Pass). Переключатель **«Не заменять выбранные forced-субтитры»**
оставляет уже выбранную дорожку, если Plex ошибочно пометил полный SRT как
forced. Можно выбрать порядок источников (**OpenSubtitles → Plex** или
**Plex → OpenSubtitles**), задать приоритетные слова релиза/провайдера
(`Crunchyroll`, `SubsPlease`, `WEB-DL`) и включить сопоставление релиза с
именем видеофайла.

Сезоны свёрнуты по умолчанию. Клик по строке сезона раскрывает серии.
У сезона есть обе галочки: выбрать все серии и исключить весь сезон.

Если при применении были ошибки, под кнопкой появится блок
**«Ошибки применения (N)»** с названием тайтла и причиной.

### Первый запуск

Сканирование **не запускается автоматически при старте контейнера**.
Первый плановый скан произойдёт через `SCAN_INTERVAL_MINUTES`, либо нажмите
«Сканировать сейчас».

---

## Как это работает

### Определение языка

Приоритет:

1. `language.overrides` из конфига (по подстроке названия или GUID);
2. TMDB `original_language`;
3. TMDB `origin_country` / `production_countries` → основной язык страны;
4. теги `<Country>` из Plex.

Примеры:

| Тайтл | TMDB | Результат |
|---|---|---|
| Squid Game | `ko`, KR | корейская дорожка + русские субтитры |
| Dune (2021) | `en`, US | английская дорожка + русские субтитры |
| Аниме | `ja`, JP | японская дорожка + русские субтитры |
| Советский фильм | `ru`, SU | русская дорожка |

Спорные случаи решаются override-правилами:

```yaml
language:
  overrides:
    - match: "Squid Game"
      lang: ko
    - match: "Attack on Titan"
      lang: ja
    - guid: "tmdb://87108"
      lang: ko
```

### Выбор аудио

Рассматриваются только реальные аудиопотоки (`streamType=2`). Комментарии и
`audio description` отбрасываются.

Приоритет по умолчанию:

```
каналы → default → битрейт → порядок в файле
```

Доступные критерии: `channels`, `default`, `bitrate`, `codec`, `atmos`,
`selected`, `index`. Их можно менять местами в веб-интерфейсе.

- `atmos` предпочитает Dolby Atmos;
- `selected` сохраняет ручной выбор;
- `codec` использует список `audio.codec_priority`;
- `audio.prefer_adult: true` ставит дорожки `18+`/`uncensored` выше остальных.

`audio.mode: original` берёт язык из метаданных, `audio.mode: fixed` всегда
использует `audio.language`.

Если дорожки нативного языка нет:

- `audio.fallback: keep` — аудио не меняется;
- `audio.fallback: first` — выбирается первая не-комментарийная дорожка.

Аудиодорожки приложение не скачивает и не создаёт.

### Субтитры

- выбирается нужный язык (`subtitles.language`);
- `forced` отбрасывается — это не Full; дорожки с названиями
  `Надписи`, `Signs`, `Signs & Songs` тоже считаются не-Full, даже если
  Plex не выставил forced-флаг;
- SDH/CC понижается в приоритете;
- текстовые кодеки предпочтительнее;
- субтитры с языком `Unknown` считаются правильными
  (`subtitles.trust_unknown: true`);
- если выбранная дорожка помечена `forced`, но на самом деле полная, она
  сохраняется (`subtitles.keep_selected_forced: true`);
- если в нужном языке есть только «forced»-дорожка, приложение может проверить
  её содержимое: скачивает поток из Plex и считает число реплик (с учётом
  длительности эпизода) и размер. Если реплик достаточно (по умолчанию
  ≥ 40 и не меньше ~4 в минуту), дорожка считается полным переводом, даже если
  Plex пометил её forced; размер используется, когда реплики посчитать не
  удалось. Для **встроенных** дорожек Plex отдаёт `HTTP 501`, поэтому
  приложение извлекает их из самого файла через `ffmpeg` (нужен доступ к медиа
  через `MEDIA_PATH`/`paths.mappings`). Если шара не смонтирована, приложение
  может прочитать оригинальный файл из Plex по HTTP
  (`subtitles.probe_http_file`) — Plex должен поддерживать range-запросы.
  Запрос к Plex ограничен `subtitles.stream_probe_timeout` (по умолчанию
  4 секунды), чтобы скан не зависал на встроенных дорожках. Отключается через
  `subtitles.probe_forced: false`, пороги задаются
  `subtitles.forced_min_bytes`, `subtitles.forced_min_cues` и
  `subtitles.forced_cues_per_minute`;
- если подходящих нет — поиск и скачивание на OpenSubtitles;
- повторный поиск для одного тайтла ограничен кулдауном OpenSubtitles
  (`subtitles.cooldown_days`, по умолчанию 7 дней; `0` — без ограничения);
  кулдаун не применяется к поиску через Plex;
- если OpenSubtitles не дал результата или скачивание не удалось, используется
  встроенный поиск Plex — тот же, что в ручном меню (нужен Plex Pass);
  отключается через `subtitles.plex_fallback: false`;
- поиск Plex выполняется с двухбуквенным (`ru`) и трёхбуквенным (`rus`) кодом
  языка: веб-клиент Plex использует ISO-639-2/B, а разные версии PMS принимают
  разные варианты;
- Plex скачивает субтитры асинхронно: приложение опрашивает тайтл до
  `subtitles.plex_refresh_timeout` секунд **без принудительного refresh** (он
  может прервать загрузку), а refresh делает только один раз в самом конце,
  если дорожка так и не появилась. Если её нет и после этого, тайтл остаётся в
  списке «ожидают индексации» и не считается применённым;
- каждый кандидат Plex и OpenSubtitles пишется в `DEBUG`-лог (название, релиз,
  провайдер, язык, forced, score); результаты, явно относящиеся к другому
  фильму/сериалу (по IMDb/TMDB id или по названию при поиске без id),
  отбрасываются;
- при исчерпании суточной квоты OpenSubtitles (`HTTP 406`,
  `remaining: -1`) приложение переключается на Plex **до конца текущего
  сканирования**, не тратя запросы на каждый следующий тайтл; следующий скан
  снова пробует OpenSubtitles;
- ошибки поиска/скачивания пишутся в лог с названием тайтла и причиной
  (`WARNING`), а при ручном применении — в блок «Ошибки применения»;
- если OpenSubtitles не вызывается, в логе теперь явно видно причину:
  `OpenSubtitles cooldown ...` или порядок источников; при вызове пишется
  `Searching OpenSubtitles` и число найденных кандидатов.
- поиск идёт по IMDb/TMDB id сериала + сезон/серия, затем по moviehash,
  затем по названию (английское/original из TMDB, потом название из Plex);
- порядок источников задаётся `subtitles.provider_priority`
  (`opensubtitles → plex` по умолчанию);
- при выборе из нескольких результатов учитываются явные слова из
  `subtitles.release_priority` (например, `Crunchyroll`) и совпадение токенов
  с именем видеофайла (`match_release`);
- если по названию пришёл другой сезон/серия, такой результат отбрасывается;
- файл сохраняется как `Movie.ru.srt` рядом с видео или загружается в Plex.

`subtitles.mode: always` ставит субтитры всегда, `foreign_only` — только когда
язык аудио отличается от языка субтитров. Переключатель есть в UI.

### Применение

Используется тот же неофициальный эндпоинт, что в `python-plexapi`:

```
PUT /library/parts/{id}?allParts=1&audioStreamID=..&subtitleStreamID=..
```

Plex хранит выбор по аккаунту и GUID тайтла. Токен сервера — аккаунт
владельца; для общих пользователей добавьте их токены в `plex.user_tokens`.

### Обработанные тайтлы

После реального применения тайтл записывается в SQLite `processed_items`
вместе с отпечатком настроек и `updatedAt`. Повторно он не сканируется.
Явно исключённые тайтлы записываются так же.

Если изменить настройки выбора дорожек или субтитров, отпечаток меняется —
библиотека один раз пересматривается. Замена файла (новый `updatedAt`) тоже
вызывает повторную проверку.

---

## Настройки

### Переменные окружения

**Обязательные:** `PLEX_URL`, `PLEX_TOKEN`. **Рекомендуется:** `TMDB_TOKEN`.
Остальные помечены как `опц.` — их можно не задавать. OpenSubtitles нужен
только для скачивания субтитров, прокси — только если требуется.

| Переменная | По умолчанию | Обязательность | Описание |
|---|---|---|---|
| `PLEX_URL` | — | **да** | Адрес Plex Media Server |
| `PLEX_TOKEN` | — | **да** | `X-Plex-Token` |
| `TMDB_TOKEN` | — | реком. | v3 API key или v4 read token |
| `OPENSUBTITLES_API_KEY` | — | опц. | API key OpenSubtitles |
| `OPENSUBTITLES_USERNAME` / `OPENSUBTITLES_PASSWORD` | — | опц. | Аккаунт для скачивания |
| `APPLY` | `false` | опц. | Начальное значение авто-применения; UI перекрывает |
| `AUDIO_MODE` / `AUDIO_LANGUAGE` | `original` / — | опц. | Начальные настройки языка аудио |
| `AUDIO_PREFER_ADULT` | `true` | опц. | Предпочитать 18+/uncensored |
| `SUBTITLE_LANG` | `ru` | опц. | Язык субтитров |
| `SUBTITLE_MODE` | `always` | опц. | `always` / `foreign_only` |
| `SUBTITLE_DOWNLOAD` | `true` | опц. | Скачивать отсутствующие субтитры |
| `SUBTITLE_TRUST_UNKNOWN` | `true` | опц. | Доверять субтитрам Unknown |
| `SUBTITLE_ACCEPT_FORCED_FALLBACK` | `false` | опц. | Брать forced, если полного перевода нет |
| `SUBTITLE_KEEP_SELECTED_FORCED` | `true` | опц. | Не заменять выбранную forced-дорожку |
| `SUBTITLE_PROBE_FORCED` | `true` | опц. | Проверять содержимое forced-дорожки и считать её полной, если она большая |
| `SUBTITLE_PROBE_EMBEDDED` | `true` | опц. | Извлекать встроенные дорожки через ffmpeg |
| `SUBTITLE_PROBE_HTTP_FILE` | `true` | опц. | Если медиа не смонтировано, читать файл из Plex по HTTP |
| `SUBTITLE_STREAM_PROBE_TIMEOUT` | `4` | опц. | Таймаут запроса потока из Plex, секунд |
| `SUBTITLE_FFMPEG_TIMEOUT` | `10` | опц. | Таймаут извлечения встроенного субтитра, секунд |
| `SUBTITLE_FORCED_MIN_BYTES` | `8000` | опц. | Порог размера субтитра для проверки forced |
| `SUBTITLE_FORCED_MIN_CUES` | `40` | опц. | Минимальное число реплик для проверки forced |
| `SUBTITLE_FORCED_CUES_PER_MINUTE` | `4` | опц. | Сколько реплик в минуту считать признаком полного перевода |
| `SUBTITLE_PROVIDER_PRIORITY` | `opensubtitles,plex` | опц. | Порядок источников субтитров |
| `SUBTITLE_RELEASE_PRIORITY` | — | опц. | Приоритетные слова релиза/провайдера |
| `SUBTITLE_MATCH_RELEASE` | `true` | опц. | Сравнивать релиз с именем файла |
| `SUBTITLE_PLEX_FALLBACK` | `true` | опц. | Использовать поиск субтитров Plex, если OpenSubtitles не сработал |
| `SUBTITLE_PLEX_REFRESH_TIMEOUT` | `90` | опц. | Секунды ожидания индексации Plex-субтитра |
| `SUBTITLE_COOLDOWN_DAYS` | `7` | опц. | Кулдаун OpenSubtitles; `0` — без ограничения |
| `SUBTITLE_UPLOAD_MODE` | `auto` | опц. | `auto` / `sidecar` / `plex` |
| `SCAN_INTERVAL_MINUTES` | `60` | опц. | Интервал плановых сканов |
| `SCAN_RECENT_DAYS` | `0` | опц. | Только новые за N дней |
| `IGNORE_LABELS` | `PNA_IGNORE` | опц. | Метки-исключения через запятую |
| `WEBUI_ENABLED` | `true` | опц. | Поднимать веб-интерфейс |
| `WEBUI_PORT` | `8099` | опц. | Порт интерфейса |
| `WEBUI_PASSWORD` | — | опц. | Необязательный Basic-auth пароль |
| `UI_SETTINGS_PATH` | `/config/ui-settings.yaml` | опц. | Файл настроек из UI |
| `STATE_PATH` | `/config/state.db` | опц. | SQLite-состояние |
| `PUID` / `PGID` | `1000` / `1000` | опц. | uid/gid процесса |
| `CONFIG_DIR` | `./config` | опц. | Хост-папка для `/config` в compose |
| `MEDIA_PATH` | `./media` | опц. | Хост-путь к медиатеке для `/media` |
| `PLEX_MEDIA_PATH` | — | опц. | Путь, как его видит Plex; маппится на `MEDIA_ROOT` (`/media`) |
| `DOCKERHUB_USER` / `TAG` | `skatenok` / `latest` | опц. | Имя образа для compose |
| `FORCE_IPV4` | `false` | опц. | Только IPv4 для внешних запросов |
| `SOCKS5_PROXY` | — | опц. | SOCKS5 только для TMDB/OpenSubtitles |
| `SOCKS5_USERNAME` / `SOCKS5_PASSWORD` | — | опц. | Креды прокси |
| `HTTP_PROXY` / `HTTPS_PROXY` / `NO_PROXY` | — | опц. | HTTP-прокси для внешних запросов |
| `LOG_LEVEL` | `INFO` | опц. | `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `TZ` | `Europe/Moscow` | опц. | Часовой пояс контейнера |

`${VAR:-default}` в `docker-compose.yml` означает: значение из `.env`, иначе
значение по умолчанию.

### config.yaml

Все параметры можно задать в `config/config.yaml` (пример —
`config/config.example.yaml`). Переменные окружения имеют приоритет над YAML,
а настройки из веб-интерфейса — приоритет над переменными.

Основные ключи:

| Ключ | По умолчанию | Описание |
|---|---|---|
| `scan.apply` | `false` | Авто-применение |
| `scan.interval_minutes` | `60` | Интервал плановых сканов |
| `scan.recent_days` | `0` | Только новые за N дней |
| `scan.ignore_labels` | `["PNA_IGNORE"]` | Пропускать тайтлы с меткой |
| `audio.mode` | `original` | `original` / `fixed` |
| `audio.language` | — | Язык для `fixed` |
| `audio.fallback` | `keep` | `keep` / `first` |
| `audio.priority` | `[channels, default, bitrate, index]` | Приоритет аудио |
| `audio.codec_priority` | `[truehd, mlp, dts-hd, ...]` | Приоритет кодеков |
| `audio.prefer_adult` | `true` | Предпочитать 18+/uncensored |
| `subtitles.language` | `ru` | Язык субтитров |
| `subtitles.mode` | `always` | `always` / `foreign_only` |
| `subtitles.download` | `true` | Скачивать отсутствующие |
| `subtitles.trust_unknown` | `true` | Доверять Unknown |
| `subtitles.keep_selected_forced` | `true` | Не заменять уже выбранную forced-дорожку |
| `subtitles.probe_forced` | `true` | Проверять размер/число реплик у forced-дорожки |
| `subtitles.probe_embedded` | `true` | Извлекать встроенные дорожки через ffmpeg |
| `subtitles.probe_http_file` | `true` | Читать файл из Plex по HTTP, если нет доступа к шаре |
| `subtitles.stream_probe_timeout` | `4` | Таймаут запроса потока из Plex, секунд |
| `subtitles.ffmpeg_timeout` | `10` | Таймаут ffmpeg, секунд |
| `subtitles.forced_min_bytes` | `8000` | Порог размера, байт |
| `subtitles.forced_min_cues` | `40` | Минимальное число реплик |
| `subtitles.forced_cues_per_minute` | `4` | Реплик в минуту для полного перевода |
| `subtitles.provider_priority` | `[opensubtitles, plex]` | Порядок источников субтитров |
| `subtitles.release_priority` | `[]` | Приоритетные слова релиза/провайдера |
| `subtitles.match_release` | `true` | Сравнивать релиз с именем файла |
| `subtitles.plex_fallback` | `true` | Если OpenSubtitles не сработал, искать через Plex (Plex Pass) |
| `subtitles.plex_refresh_timeout` | `90` | Сколько секунд ждать индексации скачанного Plex субтитра |
| `subtitles.cooldown_days` | `7` | Кулдаун повторного поиска в OpenSubtitles; `0` — без ограничения |
| `subtitles.accept_forced_fallback` | `false` | Брать forced, если Full нет |
| `subtitles.upload_mode` | `auto` | `auto` / `sidecar` / `plex` |
| `paths.mappings` | `[]` | Хост → контейнер |
| `plex.user_tokens` | `[]` | Токены общих пользователей |
| `language.overrides` | `[]` | Ручные правила языка |
| `webui.port` | `8099` | Порт интерфейса |
| `network.force_ipv4` | `false` | Только IPv4 |
| `network.socks5.*` | — | SOCKS5 для TMDB/OpenSubtitles |

Все ключи `config.yaml` опциональны. Обязательные параметры (`PLEX_URL`,
`PLEX_TOKEN`) задаются в `.env` или в `plex`-секции конфига.

### SOCKS5

```env
SOCKS5_PROXY=192.168.1.5:1080
SOCKS5_USERNAME=user
SOCKS5_PASSWORD=secret
```

Поддерживаются `host:port`, `socks5://host:port`, `socks5h://host:port`.
По умолчанию используется `socks5h` — DNS резолвит прокси. Plex всегда идёт
напрямую.

Проверка:

```bash
docker compose run --rm plex-native-audio proxy-test
```

---

## Обслуживание

```bash
docker compose logs -f                 # логи
docker compose restart                 # перезапустить
docker compose down                    # остановить (данные сохраняются)
docker compose pull && docker compose up -d   # обновить
```

### Бэкап

Достаточно сохранить:

- `config/state.db` (вместе с `-wal`/`-shm`, если есть);
- `config/ui-settings.yaml`;
- `config/config.yaml`.

В них нет токенов, если они заданы только в `.env`.

### Сброс обработанных тайтлов

Чтобы заставить приложение пересканировать всё:

1. измените любую настройку выбора дорожек/субтитров в UI — отпечаток
   изменится, и библиотека пересмотрится один раз;
2. или остановите контейнер и удалите `config/state.db` — вместе с ним
   очистятся кэш TMDB, история и кулдауны субтитров.

### Диагностика

```bash
docker compose run --rm plex-native-audio doctor
docker compose run --rm plex-native-audio proxy-test
docker compose run --rm plex-native-audio report
```

**Plex нашёл субтитр вручную, а приложение пишет «not indexed yet».** Включите
подробный лог (`LOG_LEVEL=DEBUG`), повторите применение и посмотрите строки
`Plex subtitle candidate` / `Plex subtitle download response`. Проверьте, что:

- у сервера активен Plex Pass (без него on-demand поиск и скачивание не работают);
- в Plex не исчерпан лимит загрузок субтитров для аккаунта;
- `SUBTITLE_PLEX_REFRESH_TIMEOUT` не слишком мал (по умолчанию 90 секунд);
- Plex Media Server видит интернет и его собственный лог не содержит
  `Failed to download subtitle`.

Если Plex скачал дорожку, но она не появилась в списке, подождите минуту и
запустите скан ещё раз — приложение увидит её при следующем проходе.

Разобрать один тайтл:

```bash
docker compose exec plex-native-audio python -m app subtitle-debug --rating-key 12345
```

`ratingKey` — это id тайтла из адреса Plex Web
(`...details?key=/library/metadata/12345`), а не id потока
`/library/streams/407023` из лога.

**В сканировании снова появляется тайтл только с forced-дорожкой.** Посмотрите
примечание к строке:

- `forced subtitle '...' looks like a real forced track (N cues, M bytes)` —
  приложение прочитало дорожку, но реплик меньше порога. Если вы уверены, что
  это полный перевод, уменьшите `SUBTITLE_FORCED_CUES_PER_MINUTE` или
  `SUBTITLE_FORCED_MIN_CUES`;
- `forced subtitle '...' could not be read from Plex (HTTP 501, ...)` — Plex
  отдаёт через `/library/streams` только **sidecar**-субтитры, а встроенные
  (embedded) дорожки возвращают `501`. Приложение пытается извлечь такую
  дорожку через `ffmpeg`: сначала из файла внутри контейнера
  (`MEDIA_PATH`/`paths.mappings`), затем по HTTP из Plex
  (`subtitles.probe_http_file`). Если извлечь не удалось, можно включить
  `SUBTITLE_ACCEPT_FORCED_FALLBACK=true`, вынести дорожку в отдельный
  `.ru.srt` или снять forced-флаг в файле (`mkvpropedit`/`ffmpeg`);
- `HTTP 403` — токен/права или reverse proxy; `HTTP 404` — неверный id/формат
  или Plex не видит файл; `HTTP 502/504` — reverse proxy блокирует
  `/library/streams`, попробуйте прямой адрес Plex;
- `Plex marks '...' as forced, but it looks like a full track` — дорожка
  распознана как полная, повторно скачиваться не будет.

---

## Команды

```text
python -m app doctor                 # конфиг, Plex, TMDB, OpenSubtitles, пути
python -m app scan [--dry-run|--apply] [--recent-days N] [--library TEXT] [--limit N] [--json]
python -m app daemon [--once]        # периодические сканы + веб-интерфейс
python -m app webui                  # только веб-интерфейс
python -m app proxy-test             # проверка SOCKS5
python -m app report [--limit N]     # последние решения из SQLite
python -m app subtitle-debug --rating-key 12345  # разбор субтитров одного тайтла
```

Полезные флаги: `--config path\to\config.yaml`, `--verbose`.

---

## Структура проекта

```text
app/
  config.py        конфиг: defaults -> .env/YAML -> env -> UI overrides
  plex.py          Plex API, пагинация, PUT /library/parts
  tmdb.py          TMDB + кэш в SQLite
  metadata.py      определение оригинального языка
  languages.py     ISO-коды, страны -> языки
  planner.py       выбор аудио/субтитров
  opensubtitles.py поиск/скачивание, moviehash
  subtitles.py     sidecar-файлы, кодировки, upload
  engine.py        оркестрация обработки тайтлов
  scanner.py       обход библиотек и пропуск обработанных
  subtitle_manager.py скачивание/поиск субтитров, fallback Plex, квоты
  track_applier.py применение дорожек в Plex и описание изменений
  settings_hash.py отпечаток настроек обработки
  settings.py      валидация и сохранение настроек UI
  webui.py         HTTP-сервер интерфейса
  static/index.html
  state.py         SQLite: кэш, решения, кулдауны, processed_items
  main.py          CLI
tests/             157 тестов
Dockerfile
docker-entrypoint.sh
docker-compose.yml
config/config.example.yaml
.env.example
README.md
```

---

## Частые вопросы

**Веб-интерфейс не открывается.** Проверьте `WEBUI_ENABLED`, порт
`WEBUI_PORT` и публикацию порта в Docker. `doctor` не проверяет UI, но
`docker compose logs` покажет ошибку bind.

**Кнопка «Применить изменения» неактивна после применения.** Оставшиеся
тайтлы сохраняют снятые галочки. Отметьте нужные вручную; авто-перевыбора нет.
Если строк не осталось — кнопка неактивна корректно.

**Появились ошибки применения.** Под кнопкой есть блок «Ошибки применения (N)»
с названием и причиной. Частые причины: субтитры не найдены на OpenSubtitles,
исчерпан лимит, неверные логин/пароль, Plex вернул ошибку.

**Субтитры не скачиваются.** В логе теперь есть `WARNING` с названием тайтла и
причиной (`subtitle download failed`, `HTTP 406`, `looks invalid` и т.п.).
Если OpenSubtitles не сработал, включён fallback на поиск Plex (как ручной).
Проверьте Plex Pass, логин OpenSubtitles и кулдаун: при `0` повторный поиск
разрешён на каждом скане.

**`unable to open database file`.** Каталог `/config` недоступен на запись.
Укажите `PUID`/`PGID` владельца каталога или выполните
`sudo chown -R 1000:1000 ./config`.

**`Network is unreachable` / таймауты TMDB.** Запустите `doctor` и
`proxy-test`. Попробуйте `FORCE_IPV4=true`, проверьте firewall/NAS и прокси.

**Нет аудиодорожки нативного языка.** При `audio.fallback: keep` аудио не
меняется; при `first` выбирается первая не-комментарийная. Приложение не
создаёт аудиодорожки.

**Субтитры в Plex отмечены как Unknown.** Считаются правильными
(`subtitles.trust_unknown: true`). Отключите в UI, если хотите скачивать
русские принудительно.

**Почему не было сканирования при старте?** Так задумано: только кнопка
«Сканировать сейчас» или `SCAN_INTERVAL_MINUTES`.

**Как пересканировать всё?** Измените настройки выбора или удалите
`config/state.db` (потеряются кэш и история).

**Plex не применяет выбор на новом клиенте.** Новые клиенты Plex иногда
переопределяют серверный выбор при старте — это ограничение Plex.

**`docker compose up` собирает образ вместо скачивания.** Сначала выполните
`docker compose pull`.

---

## Ссылки

- Docker Hub: <https://hub.docker.com/repository/docker/skatenok/plex-native-audio/general>
- GitHub: <https://github.com/skatenok/plex-native-audio>
- Plex token: <https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/>
- TMDB API: <https://www.themoviedb.org/settings/api>
- OpenSubtitles: <https://www.opensubtitles.com>














