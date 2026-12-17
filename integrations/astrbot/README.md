# Ma-Ru в AstrBot

Подключайте почту только к личному экземпляру AstrBot с ограниченным доступом. Встроенный агент должен использовать модель с поддержкой вызова инструментов. По умолчанию стандартному персонажу доступны все инструменты. До подключения исключите доступ из общих чатов и других профилей.

## Установка

AstrBot проверяет исполняемый файл для stdio. В стандартном списке разрешён `python`. [Пример](mcp.json) запускает `python -I -m ma_ru.cli serve` — тот же сервер, что и `ma-ru serve`. Для отдельного окружения понадобятся Git и [uv](https://docs.astral.sh/uv/getting-started/installation/).

Выполните команды под пользователем AstrBot. Для Docker установите зависимости внутри образа и сохраните почтовый профиль на защищённом постоянном томе. Ввод пароля выполняйте после запуска контейнера.

**Linux и macOS**

```sh
uv venv --python 3.13 "$HOME/.venvs/ma-ru"
uv pip install --python "$HOME/.venvs/ma-ru/bin/python" git+https://github.com/grebennikovxyz/ma-ru-plugin.git@main
"$HOME/.venvs/ma-ru/bin/python" -I -m ma_ru.cli connect --terminal
```

**Windows PowerShell**

```powershell
uv venv --python 3.13 "$HOME\.venvs\ma-ru"
uv pip install --python "$HOME\.venvs\ma-ru\Scripts\python.exe" git+https://github.com/grebennikovxyz/ma-ru-plugin.git@main
& "$HOME\.venvs\ma-ru\Scripts\python.exe" -I -m ma_ru.cli connect --terminal
```

Пароль приложения введите только в мастере. Для Linux без Secret Service см. [варианты хранения ключа в Ma-Ru](../../README.md).

## Подключение

1. В WebUI откройте **Extensions → MCP Servers → + → Advanced Settings → Import JSON**. Вставьте [mcp.json](mcp.json) и проверьте имя `ma-ru`.
2. В поле `command` укажите полный путь к Python из созданного окружения. Подставьте реальный домашний каталог вместо `$HOME`. В JSON удваивайте обратные слеши Windows. Аргументы оставьте раздельными. Для чтения без отправки замените последний аргумент на `serve-read`.
3. Сохраните сервер и дождитесь **Connected**. В **Personas → Persona Capabilities → Select specific tools** выберите для своего профиля сначала только `list_accounts`. Проверьте, что другие доступные профили не получили почтовые инструменты.
4. Попросите в личном чате «Покажи подключённые ящики Ma-Ru без чтения писем». Если Python сообщает об отсутствии `ma_ru`, сверьте путь с тем, который передали в `uv pip install --python`.

[Документация AstrBot по MCP](https://docs.astrbot.app/en/use/mcp.html) · [Проверка разрешённых программ в AstrBot](https://github.com/AstrBotDevs/AstrBot/blob/master/astrbot/core/agent/mcp_client.py).
