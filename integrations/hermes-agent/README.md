# Ma-Ru для Hermes Agent

Запустите `ma-ru status` от имени пользователя, под которым работает Hermes. Если ящик ещё не подключён, выполните `ma-ru connect`. Вводите пароль приложения только в мастере.

1. В терминале выполните `hermes mcp add ma-ru --command ma-ru --args serve`. Выберите нужные инструменты, включая `list_accounts`.
2. Для ручной настройки вместо команды перенесите запись `ma-ru` из [config.yaml](config.yaml) в раздел `mcp_servers` файла `~/.hermes/config.yaml` активного профиля. Сохраните остальные настройки. Пример использует допустимый в YAML синтаксис JSON.
3. Выполните `hermes mcp test ma-ru`, затем `/reload mcp` в чате. Спросите «Какие ящики видит Ma-Ru и какие у них права? Письма не открывай».

Для доступа только к чтению замените `serve` на `serve-read` в `args`. Если Hermes работает как служба, проверьте доступ к хранилищу паролей владельца и при необходимости укажите полный путь к `ma-ru` в `command`.

[Документация Hermes Agent по MCP](https://hermes-agent.nousresearch.com/docs/user-guide/features/mcp)
