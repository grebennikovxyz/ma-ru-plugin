# Ma-Ru для Goose

Запустите `ma-ru status` в профиле, где работает Goose. Для добавления ящика используйте `ma-ru connect`. Пароль приложения вводите в мастере. Поля `envs` и `env_keys` в примере оставлены пустыми.

1. Откройте активный файл настроек Goose. Обычно это `~/.config/goose/config.yaml` на Linux и macOS или `%APPDATA%\Block\goose\config\config.yaml` на Windows.
2. Перенесите запись `ma-ru` из [config.yaml](config.yaml) в существующий раздел `extensions`, сохранив провайдера, модель и остальные расширения. Пример записан в совместимом с YAML синтаксисе JSON. Для режима чтения замените `serve` на `serve-read`.
3. Откройте новую сессию Goose. В разделе расширений проверьте, что `ma-ru` включён. Если приложение не находит программу, укажите абсолютный путь к ней в `cmd` и перезапустите Goose.

Спросите «Какие ящики видит Ma-Ru и какие права у каждого? Письма не открывай». Для проверки достаточно `list_accounts`. Подтверждайте действия вручную.

[Формат конфигурации Goose](https://github.com/aaif-goose/goose/blob/main/documentation/docs/guides/config-files.md) · [Управление расширениями](https://github.com/aaif-goose/goose/blob/main/documentation/docs/getting-started/using-extensions.md)
