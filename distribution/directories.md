# Материалы для каталогов Ma-Ru

Перед подачей найдите репозиторий в каталоге и среди открытых заявок. Если запись уже есть, обновите её по прежнему адресу. Сохраните ссылку на заявку или карточку в задаче релиза. Для следующей версии сверяйте описание, инструкцию и ссылку на скачивание. Если сведения не менялись, ссылка на последний стабильный релиз продолжит работать.

## Карточка на английском

**Ma-Ru — Mail.ru and IMAP email for MCP**

Search messages and conversations, read attachments, manage folders and draft replies from a local MCP client. Choose permissions for each mailbox. Connect Mail.ru or another IMAP/SMTP provider through the setup wizard. Scheduled checks require an agent or scheduler running on the host. Ma-Ru is an independent open-source project.

| Field | Value |
| --- | --- |
| Repository | https://github.com/grebennikovxyz/ma-ru-plugin |
| Latest release | https://github.com/grebennikovxyz/ma-ru-plugin/releases/latest |
| Setup | https://github.com/grebennikovxyz/ma-ru-plugin#readme |
| Support | https://github.com/grebennikovxyz/ma-ru-plugin/issues |
| Category | Communication / Email |
| Tags | mail.ru, email, imap, smtp, mcp, attachments |
| License | Apache-2.0 |
| Transport | Local stdio |

After installing the Ma-Ru CLI on the host, run `ma-ru connect`. Keep application passwords in the setup wizard. Use this configuration for an MCP client with access to the installed CLI.

```json
{
  "mcpServers": {
    "ma-ru": { "command": "ma-ru", "args": ["serve"] }
  }
}
```

## Куда подать

1. **[Glama](https://glama.ai/mcp/servers)**. Проверьте [адрес карточки](https://glama.ai/mcp/servers/grebennikovxyz/ma-ru-plugin) и поиск по владельцу. Для первой подачи выберите **Add Server** и укажите репозиторий. Проверьте ссылку на исходники и команду запуска после проверки площадкой.
2. **[MCP.so](https://github.com/chatmcp/mcpso/issues/1)**. В открытой теме разработчики принимают ссылки на серверы. Для первой заявки используйте текст ниже. [Форма с платным размещением](https://mcp.so/submit) в автоматизацию не входит.
3. **[Awesome MCP Servers](https://github.com/punkpeye/awesome-mcp-servers/blob/main/CONTRIBUTING.md)**. По правилам каталога сначала нужна действующая обратная ссылка на карточку Glama с сайта или из README проекта. После её проверки добавьте одну строку по алфавиту в раздел [Communication](https://github.com/punkpeye/awesome-mcp-servers#communication) и укажите обратную ссылку в описании PR.

### Комментарий для MCP.so

> **Ma-Ru** — Local MCP server for Mail.ru and other IMAP/SMTP mailboxes. Search conversations, read attachments, organize messages and draft replies with per-mailbox permissions. Python, stdio, Apache-2.0.
>
> https://github.com/grebennikovxyz/ma-ru-plugin

### Строка для Awesome MCP Servers

```markdown
- [grebennikovxyz/ma-ru-plugin](https://github.com/grebennikovxyz/ma-ru-plugin) 🐍 ☁️ - Search Mail.ru and IMAP mailboxes, manage folders and draft replies with per-account permissions.
```
