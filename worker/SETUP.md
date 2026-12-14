# Включить мгновенные кнопки и надёжный таймер (≈10 минут, с телефона)

## 1. Токен GitHub
github.com → фото профиля → Settings → Developer settings → Personal access tokens →
Fine-grained tokens → Generate new token.
- Repository access: Only select repositories → `science-channel`
- Permissions → Repository: **Actions: Read and write**, **Contents: Read and write**
- Срок: 1 год. Скопируйте токен.

## 2. Worker
dash.cloudflare.com (бесплатный аккаунт) → Workers & Pages → Create → Create Worker →
имя `bayreuth24` → Deploy → Edit code → удалить всё, вставить весь `worker/worker.js` → Deploy.

## 3. Хранилище KV
Storage & Databases → KV → Create → имя `bayreuth24`.
Workers → `bayreuth24` → Settings → Bindings → Add → KV namespace → Variable name `KV` → `bayreuth24`.

## 4. Секреты
Workers → `bayreuth24` → Settings → Variables and Secrets → Add:
| Имя | Тип | Значение |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | Secret | токен бота из @BotFather → /mybots → бот → API Token |
| `ADMIN_CHAT_ID` | Secret | ваш Telegram ID (тот же, что в GitHub) |
| `GITHUB_TOKEN` | Secret | токен из шага 1 |
| `WEBHOOK_SECRET` | Secret | любая длинная строка из букв и цифр (30+ знаков) |
| `REPO` | Text | `tvinpick/science-channel` |
| `CHANNEL` | Text | `@Bayreuth24` |

## 5. Таймер
Workers → `bayreuth24` → Settings → Trigger Events → Add → Cron Triggers → `* * * * *` (раз в минуту).
Посты, запланированные кнопкой «🕒 Выбрать время», выходят минута в минуту; поиск новостей
по-прежнему раз в 10 минут. С таймером `*/10 * * * *` всё тоже работает, но пост может выйти
на несколько минут позже выбранного времени.

## 6. Включить кнопки
Открыть в браузере: `https://bayreuth24.<ваш-поддомен>.workers.dev/setup?key=<WEBHOOK_SECRET>`
Должно быть `"webhook": "включён"`. Проверка: `/status?key=...`.
Ручной запуск поиска: `/run?key=...&mode=news`.

## 7. Сказать GitHub, что таймер внешний
GitHub → репозиторий → Settings → Secrets and variables → Actions → Variables →
New variable `BOT_EXTERNAL_TIMER` = `true`. GitHub-таймер останется страховкой раз в час.

Откат: `/setup?key=...&off=1` и удалить переменную `BOT_EXTERNAL_TIMER`.

## Обновить код обработчика
Когда в репозитории меняется `worker/worker.js`: GitHub → файл `worker/worker.js` → кнопка «Copy raw file».
Cloudflare → Workers & Pages → `bayreuth24` → Edit code → удалить всё → вставить → Deploy.
Секреты, KV и таймер при этом сохраняются.
