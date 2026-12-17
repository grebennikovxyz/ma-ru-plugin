# Ma-Ru для GitHub Copilot

Пример рассчитан на локальный Copilot CLI или Copilot в VS Code. Команда `ma-ru` должна быть доступна там, где запускается агент. Проверьте `ma-ru status`. Для нового ящика выполните `ma-ru connect` и введите пароль приложения только в мастере.

## Copilot CLI

```sh
copilot mcp add ma-ru -- ma-ru serve
copilot mcp get ma-ru
```

Для ручной настройки вместо первой команды перенесите запись `ma-ru` из [mcp-config.json](mcp-config.json) в `mcpServers` файла `~/.copilot/mcp-config.json`. Если задан `COPILOT_HOME`, файл находится в этом каталоге. Сохраните остальные настройки. Значение `tools: ["*"]` делает доступными все инструменты сервера. Для чтения без изменений замените `serve` на `serve-read`.

Команда `copilot mcp get ma-ru` показывает конфигурацию. В открытом чате проверьте доступные инструменты командой `/mcp get ma-ru`.

## VS Code

Актуальный Copilot поддерживает общий пользовательский файл `~/.copilot/mcp-config.json`. Используйте тот же [пример](mcp-config.json). Для формата редактора с корневым ключом `servers` есть [отдельный пример](vscode/mcp.json). Он пригодится при работе со старым режимом Local в VS Code через **MCP: Open User Configuration**. Выберите один способ подключения, чтобы избежать дубликатов.

Проверьте сервер в **MCP: List Servers**. Спросите «Покажи, какие ящики доступны в Ma-Ru и с какими правами. Письма не открывай». Локальная настройка не передаёт доступ облачному агенту GitHub.

[Документация Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-mcp-servers) · [Конфигурация MCP в VS Code](https://code.visualstudio.com/docs/copilot/reference/mcp-configuration)
