# Discord OmniBot

OmniBot fixes social link previews in Discord, looks up FFXIV market prices through Universalis, and reads cryptocurrency alerts from a configured channel. Use `!xhelp` in Discord for the command list.

## Set up

1. Create a Discord bot, enable **Message Content Intent**, and invite it to the channels it should process. Grant **View Channel**, **Send Messages**, **Embed Links**, **Attach Files**, **Read Message History**, and **Add Reactions**. Grant **Manage Messages** where it should replace posts or remove reactions.
2. From the project directory, install the dependencies and create a private settings file. Python 3.12 is supported.

   ```powershell
   python -m pip install -r requirements.txt
   Copy-Item .env.example .env
   ```

3. Set `DISCORD_BOT_TOKEN` and a numeric `DISCORD_CHANNEL_ID` in `.env`. The channel ID selects the cryptocurrency alert feed. Set `DISCORD_WEBHOOK_URL` if you want errors forwarded to a Discord webhook.
4. Start the bot from the same directory with `python bot.py`.

![Illustrative OmniBot terminal output with the included sample item map](docs/terminal-example.png)

## Use the bot

| Command | Result |
| --- | --- |
| `!search NA Fire Shard` | Market listings for an item in North America. |
| `!search EU <Teamcraft import URL>` | Tax-inclusive shopping-list prices by world, with partial or missing results marked. |
| `!coin BTC` | Recent stored alerts for the ticker. |
| `!maint` | A maintenance window from the local schedule file. |
| `!uptime` | Time since the bot started. |

The example settings load three item names and two trading pairs. For a full catalog, point `ITEM_MAPPING_JSON_PATH` at a UTF-8 JSON object mapping item IDs to names. `PAIRS_FILE` accepts one trading pair per line. Point `MAINTENANCE_FILE_PATH` at the schedule JSON containing `maintenance_start_time` and `maintenance_end_time` as Unix timestamps.

OmniBot can delete and repost supported links with the sender's display name and attachments. It logs corrected links locally. Restrict its channel access to the places where you want that behavior. [Privacy policy](PRIVACY.md) · [Terms of service](TERMS.md)

## License

The source code is licensed under the GNU Affero General Public License, version 3 or later (`AGPL-3.0-or-later`). [Full license](LICENSE)
