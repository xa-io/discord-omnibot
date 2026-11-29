"""Offline maintenance checks; load selected source definitions without bot startup."""

import ast
import asyncio
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

import discord
from discord.ext import commands


ROOT = Path(__file__).resolve().parents[1]
SOURCE_PATH = ROOT / 'bot.py'
SOURCE = ast.parse(SOURCE_PATH.read_text(encoding='utf-8-sig'))
TEST_BOT = commands.Bot(command_prefix='!', intents=discord.Intents.none())
SCOPE = {
    'os': SimpleNamespace(getenv=lambda key, default: default), 'asyncio': asyncio, 'json': json, 'time': time, 'discord': discord,
    'bot': TEST_BOT, 'message_author_map': {}, 'message_pages': {},
    'use_pairs_file_feature': True, 'show_coin_in_help_menu': True,
    'use_ffxiv_universalis_api': True,
}
SELECTED = [node for node in SOURCE.body if (
    isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    and node.name in {'load_maintenance_embed', 'maintenance_command', 'xhelp_command',
                      'send_embed', 'on_reaction_add'}
) or (
    isinstance(node, ast.Assign)
    and any(isinstance(target, ast.Name) and target.id == 'MAINTENANCE_FILE_PATH'
            for target in node.targets)
)]
SCOPE['schedule_control_expiry'] = unittest.mock.Mock()
exec(compile(ast.Module(body=SELECTED, type_ignores=[]), str(SOURCE_PATH), 'exec'), SCOPE)


class MaintenanceTests(unittest.IsolatedAsyncioTestCase):
    START = 1788847200
    END = 1788861600

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'maintenance_hours.json'
        self.write_window(self.START, self.END)
        SCOPE['message_author_map'].clear()
        SCOPE['message_pages'].clear()
        self.bot_message = SimpleNamespace(
            id=123, add_reaction=AsyncMock(), remove_reaction=AsyncMock(), delete=AsyncMock(),
        )
        self.context = SimpleNamespace(
            send=AsyncMock(return_value=self.bot_message),
            message=SimpleNamespace(delete=AsyncMock()),
            author=SimpleNamespace(id=456, display_name='Tester', bot=False,
                                   avatar=SimpleNamespace(url='https://example.com/avatar.png')),
        )

    def write_window(self, start, end):
        self.path.write_text(json.dumps({
            'maintenance_start_time': start,
            'maintenance_end_time': end,
        }), encoding='utf-8')

    def read_at(self, now):
        with patch.object(time, 'time', return_value=now):
            return SCOPE['load_maintenance_embed'](self.path)

    async def invoke_at(self, now):
        with patch.dict(SCOPE, {'MAINTENANCE_FILE_PATH': str(self.path)}), \
                patch.object(time, 'time', return_value=now), \
                patch.object(asyncio, 'sleep', new_callable=AsyncMock):
            await TEST_BOT.get_command('maint').callback(self.context)
        return self.context.send.await_args.kwargs['embed']

    def assert_no_maintenance(self, embed):
        self.assertEqual(0x00FF00, embed.color.value)
        self.assertEqual('There are no upcoming maintenance windows detected.', embed.description)
        self.assertNotIn('<t:', embed.description)

    def test_portable_path_default(self):
        self.assertEqual(
            'maintenance_hours.json',
            SCOPE['MAINTENANCE_FILE_PATH'],
        )

    def test_upcoming_orange_with_exact_two_line_timestamps(self):
        embed = self.read_at(self.START - 1)
        self.assertEqual(0xFFA500, embed.color.value)
        self.assertIn('Upcoming', embed.title)
        self.assertEqual([
            '**From:** <t:1788847200:S>', '**To:** <t:1788861600:S>',
        ], embed.description.splitlines())

    def test_active_red(self):
        embed = self.read_at(self.START + 1)
        self.assertEqual(0xFF0000, embed.color.value)
        self.assertIn('In Progress', embed.title)
        self.assertEqual(2, len(embed.description.splitlines()))

    def test_exact_start_is_active(self):
        self.assertEqual(0xFF0000, self.read_at(self.START).color.value)

    def test_just_before_end_is_active(self):
        self.assertEqual(0xFF0000, self.read_at(self.END - 0.01).color.value)

    def test_exact_end_has_no_maintenance(self):
        self.assert_no_maintenance(self.read_at(self.END))

    def test_expired_window_has_no_maintenance(self):
        self.assert_no_maintenance(self.read_at(self.END + 1))

    def test_zero_window_has_no_maintenance(self):
        self.write_window(0, 0)
        self.assert_no_maintenance(self.read_at(self.START))

    def test_invalid_schema_rejected(self):
        for data in ([], None, {}, {'maintenance_start_time': self.START},
                     {'maintenance_end_time': self.END}):
            with self.subTest(data=data):
                self.path.write_text(json.dumps(data), encoding='utf-8')
                with self.assertRaises(ValueError):
                    self.read_at(self.START)

    def test_invalid_timestamps_rejected(self):
        for start, end in ((0, self.END), (self.START, 0), (-1, self.END),
                           (self.END, self.START), (self.START, self.START),
                           ('1788847200', self.END), (self.START, '1788861600'),
                           (True, self.END), (self.START, False),
                           (float(self.START), self.END), (self.START, None)):
            with self.subTest(start=start, end=end):
                self.write_window(start, end)
                with self.assertRaises(ValueError):
                    self.read_at(self.START)

    def test_utf8_bom_supported(self):
        data = self.path.read_text(encoding='utf-8')
        self.path.write_text(data, encoding='utf-8-sig')
        self.assertEqual(0xFFA500, self.read_at(self.START - 1).color.value)

    async def test_registered_command_sends_embed_and_rereads_file(self):
        self.assertEqual(0xFFA500, (await self.invoke_at(self.START - 1)).color.value)
        self.write_window(0, 0)
        self.assert_no_maintenance(await self.invoke_at(self.START - 1))
        self.assertEqual(2, self.context.send.await_count)

    async def test_command_updates_status_as_time_passes(self):
        for now, color in ((self.START - 1, 0xFFA500), (self.START, 0xFF0000),
                           (self.END, 0x00FF00)):
            with self.subTest(now=now):
                self.assertEqual(color, (await self.invoke_at(now)).color.value)

    async def test_command_deletes_request_and_author_can_delete_embed(self):
        embed = await self.invoke_at(self.START)
        self.context.message.delete.assert_awaited_once_with()
        self.bot_message.add_reaction.assert_awaited_once_with('\u267b\ufe0f')
        self.assertEqual(self.context.author.id, SCOPE['message_author_map'][self.bot_message.id])
        self.assertEqual('Requested by Tester', embed.footer.text)
        reaction = SimpleNamespace(message=self.bot_message, emoji='\u267b\ufe0f')
        await SCOPE['on_reaction_add'](reaction, self.context.author)
        self.bot_message.delete.assert_awaited_once_with()
        self.assertNotIn(self.bot_message.id, SCOPE['message_author_map'])

    async def test_other_user_cannot_delete_maintenance_embed(self):
        await self.invoke_at(self.START)
        self.assertIn(self.bot_message.id, SCOPE['message_author_map'])
        reaction = SimpleNamespace(message=self.bot_message, emoji='\u267b\ufe0f')
        await SCOPE['on_reaction_add'](reaction, SimpleNamespace(id=789, bot=False))
        self.bot_message.delete.assert_not_awaited()
        self.assertIn(self.bot_message.id, SCOPE['message_author_map'])

    async def test_missing_file_shows_unavailable(self):
        self.path.unlink()
        with patch('builtins.print'):
            embed = await self.invoke_at(self.START)
        self.assertEqual(0x808080, embed.color.value)
        self.assertIn('Status Unavailable', embed.title)
        self.assertNotIn(str(self.path), embed.description)

    async def test_malformed_or_invalid_json_shows_unavailable(self):
        for raw in (b'{', b'{}', b'null', b'\xff\xfe\xff'):
            with self.subTest(raw=raw), patch('builtins.print'):
                self.path.write_bytes(raw)
                embed = await self.invoke_at(self.START)
                self.assertEqual(0x808080, embed.color.value)
                self.assertIn('Status Unavailable', embed.title)

    async def test_permission_error_shows_unavailable(self):
        with patch('builtins.open', side_effect=PermissionError), patch('builtins.print'):
            embed = await self.invoke_at(self.START)
        self.assertEqual(0x808080, embed.color.value)
        self.assertIn('Status Unavailable', embed.title)

    async def test_cancellation_does_not_send_a_response(self):
        with patch.dict(SCOPE, {'load_maintenance_embed': unittest.mock.Mock(
                side_effect=asyncio.CancelledError)}):
            with self.assertRaises(asyncio.CancelledError):
                await self.invoke_at(self.START)
        self.context.send.assert_not_awaited()

    async def test_help_includes_maintenance_when_other_features_disabled(self):
        send = AsyncMock()
        with patch.dict(SCOPE, {
            'send_embed': send, 'use_pairs_file_feature': False,
            'show_coin_in_help_menu': False, 'use_ffxiv_universalis_api': False,
        }):
            await TEST_BOT.get_command('xhelp').callback(self.context)
        embed = send.await_args.args[1]
        self.assertTrue(any('`!maint`' in field.value for field in embed.fields))


if __name__ == '__main__':
    unittest.main()
