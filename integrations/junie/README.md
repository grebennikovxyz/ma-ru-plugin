# Ma-Ru в JetBrains Junie

1. [Установите Ma-Ru](../../README.md) там, где запускается Junie. От имени того же пользователя выполните `ma-ru connect`. Введите пароль приложения только в мастере.
2. В доверенном проекте создайте `.junie/mcp/mcp.json` по [примеру](mcp.json). Если файл уже есть, добавьте только запись `ma-ru` внутрь `mcpServers`. В PhpStorm открыть настройки Junie можно двойным нажатием Shift и поиском **MCP Settings**.
3. Перезапустите сеанс Junie. Проверьте сервер в **MCP Settings → Status** в IDE или попросите в личном чате «Покажи подключённые ящики Ma-Ru без чтения писем». Если `list_accounts` вернул пустой список, проверьте пользователя и `ma-ru status`.

Junie запускает `ma-ru serve` через stdio. Если IDE не видит команду, укажите в `command` абсолютный путь из `Get-Command ma-ru` в PowerShell или `command -v ma-ru` в терминале macOS/Linux. Для доступа только на чтение замените `serve` на `serve-read`. Не добавляйте учётные данные в проект.

Документация JetBrains — [настройка MCP в Junie](https://junie.jetbrains.com/docs/junie-cli-mcp-configuration.html) и [пример в PhpStorm](https://blog.jetbrains.com/phpstorm/2025/09/connect-mcp-servers-to-junie-in-phpstorm/).
