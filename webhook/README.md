# Ускоренная обработка одобрений (не активирована по умолчанию)
Cloudflare Workers Free + D1 принимает callback_query, хранит решение и запускает Approve через GitHub API. Worker не имеет Telegram-токена и не публикует новости. Python проверяет администратора и использует прежние блокировки, контроль срока, контрольные записи состояния и общую историю. GitHub может задержать запуск; это не гарантия мгновенной публикации.

## Настройка
1. Создать бесплатный Cloudflare Worker и D1. Выполнить schema.sql в консоли D1; привязать базу как DB. Заменить код Worker содержимым worker.js, добавить cron */5 * * * для восстановления очереди.
2. Создать fine-grained GitHub PAT только для tvinpick/science-channel, Actions: Read and write (Metadata read). Не давать доступ к Contents write. Сохранить только как secret GITHUB_DISPATCH_TOKEN в Worker.
3. В Worker добавить secret TELEGRAM_WEBHOOK_SECRET (случайная строка 32+ символов, только A-Z a-z 0-9 _ -), QUEUE_TOKEN (другая случайная строка 32+ символов) и ADMIN_CHAT_ID (существующий ID администратора). Не отправлять значения в чат.
4. В GitHub добавить repository variable APPROVAL_QUEUE_URL (HTTPS корень Worker без /telegram) и repository secret APPROVAL_QUEUE_TOKEN (тот же QUEUE_TOKEN). До активации webhook используется прежний getUpdates. Проверить /health через авторизованный запрос. Обработать уже накопленные решения через Approve.
5. Активировать webhook отдельным контролируемым запуском только после проверки очереди; allowed_updates=["callback_query"], secret_token=TELEGRAM_WEBHOOK_SECRET, drop_pending_updates=false. Telegram не допускает одновременный webhook и getUpdates; не переключать до готовности.
6. Проверить на настоящем одобрении (без тестовой публикации в канале). Убедиться в callback-ответе, старте Approve, сохранении ссылки и ack очереди. При отказе GitHub очередь не теряет событие.
7. Откат: отключить webhook с drop_pending_updates=false только после обработки/сверки D1, затем удалить переменную и secret очереди из GitHub. Не удалять D1 до сверки оставшихся решений.
