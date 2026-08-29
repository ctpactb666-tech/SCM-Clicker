Патч для SCM Clicker (bot_1787818964_2094_ivan-amen), репозиторий SCM-Clicker.

Что внутри:
- clicker_api.py  (изменён: добавлены /api/assistant/topic/messages, /send, /send_voice)
- bot.py           (изменён: bot доступен как web_app['bot'], подключён AssistantChatMirrorMiddleware)
- assistant_group_bridge.py  (новый файл: middleware, зеркалирующее сообщения группы в базу)

Как применить:
1. Замени эти 3 файла в корне репозитория SCM-Clicker на эти версии
   (или вручную перенеси изменения, если у тебя есть несохранённые правки в этих файлах).
2. Закоммить и запушь в main.
3. Bothost сам пересоберёт и перезапустит бота при пуше в GitHub
   (или зайди в Bothost и перезапусти бота вручную, если автодеплой не настроен).

Ничего в базе данных менять не нужно - используются уже существующие
колонки таблицы clicker_chat_messages (source, telegram_chat_id,
telegram_main_message_id и т.д.), они были в схеме, просто не заполнялись.
