# Ma-Ru для OpenHands CLI

Используйте локальный OpenHands CLI в профиле владельца ящика. Проверьте `ma-ru status`. При первом подключении запустите `ma-ru connect` и введите пароль приложения в мастере.

```sh
openhands mcp add ma-ru --transport stdio ma-ru -- serve
openhands mcp get ma-ru
```

При ручной настройке пропустите первую команду. Перенесите запись `ma-ru` из [mcp.json](mcp.json) в раздел `mcpServers` файла `~/.openhands/mcp.json`, сохранив другие серверы. Если задана переменная `OPENHANDS_PERSISTENCE_DIR`, используйте файл `mcp.json` из указанного в ней каталога.

Откройте новую сессию и спросите «Покажи адреса и права ящиков Ma-Ru без чтения писем». Для режима чтения замените `serve` на `serve-read` и перезапустите клиент.

При работе в контейнере или на другом хосте сначала проверьте, где выполняется MCP-команда. Локальный сервер использует профиль этого пользователя. Не копируйте хранилище паролей в проект или образ контейнера.

[Поддержка MCP в OpenHands](https://docs.openhands.dev/overview/model-context-protocol) · [Аргументы OpenHands CLI](https://github.com/OpenHands/OpenHands-CLI/blob/main/openhands_cli/argparsers/mcp_parser.py)
