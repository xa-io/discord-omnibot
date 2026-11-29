"""Offline Teamcraft regression tests; never import/start the production bot."""

import ast
import asyncio
import base64
import binascii
import io
import itertools
import random
import re
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit, unquote
import unittest
from unittest.mock import AsyncMock, patch

import aiohttp
import discord

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ast.parse((ROOT / 'bot.py').read_text(encoding='utf-8-sig'))
NAMES = {'parse_teamcraft_import', 'cheapest_stack_purchase', 'rank_teamcraft_worlds',
         'fetch_teamcraft_data', 'search_teamcraft', 'search_item',
         'send_teamcraft_response', 'on_reaction_add'}
SELECTED = [node for node in SOURCE.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in NAMES]
for node in SELECTED:
    node.decorator_list = []
SCOPE = dict(globals(), UNIVERSALIS_API_URL='https://universalis.app/api/v2', item_mapping={}, message_author_map={}, message_pages={})
SCOPE['schedule_control_expiry'] = unittest.mock.Mock()
exec(compile(ast.Module(body=SELECTED, type_ignores=[]), 'bot.py', 'exec'), SCOPE)


def link(rows):
    return 'https://ffxivteamcraft.com/import/' + base64.b64encode(rows.encode()).decode().rstrip('=')


def listing(world=1, quantity=1, price=10, tax=0):
    return {'worldID': world, 'worldName': f'World{world}', 'quantity': quantity,
            'pricePerUnit': price, 'tax': tax, 'lastReviewTime': 1700000000}


def response(records):
    return {'items': {str(i): {'listings': rows, 'listingsCount': len(rows)}
                      for i, rows in records.items()}, 'unresolvedItems': []}


def make_context():
    messages = []
    async def send(*args, **kwargs):
        message = SimpleNamespace(id=1000 + len(messages), delete=AsyncMock(),
                                  add_reaction=AsyncMock(), remove_reaction=AsyncMock())
        messages.append(message)
        return message
    return SimpleNamespace(send=AsyncMock(side_effect=send), messages=messages,
                           message=SimpleNamespace(delete=AsyncMock()),
                           author=SimpleNamespace(id=77, bot=False))


class ImportTests(unittest.TestCase):
    def test_decode_merge_and_angle_brackets(self):
        url = link('7086,null,1;33274,null,1;7086,0,4')
        self.assertEqual(SCOPE['parse_teamcraft_import']('<' + url + '>'), {7086: 5, 33274: 1})

    def test_multi_item_quantities(self):
        rows = ";".join(f"{i},null,{3 if i <= 10 else 2}" for i in range(1, 28))
        items = SCOPE['parse_teamcraft_import'](link(rows))
        self.assertEqual((len(items), sum(items.values())), (27, 64))

    def test_reject_malformed_rows_and_bounds(self):
        for rows in ('', '1,null,0', '1,null,-2', '0,null,1', '1,null,1000',
                     '1,null,900;1,null,100', '1,null,1;garbage', '1,true,1',
                     ';'.join(f'{i},null,1' for i in range(1, 52))):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                SCOPE['parse_teamcraft_import'](link(rows))

    def test_reject_wrong_host_scheme_path_and_base64(self):
        for url in ('http://ffxivteamcraft.com/import/MQ', 'https://evil.test/import/MQ',
                    'https://ffxivteamcraft.com.evil.test/import/MQ',
                    'https://ffxivteamcraft.com/lists/abc',
                    'https://ffxivteamcraft.com/import/!!!', 'x' * 16001):
            with self.subTest(url=url[:80]), self.assertRaises(ValueError):
                SCOPE['parse_teamcraft_import'](url)


class PricingTests(unittest.TestCase):
    def test_whole_stack_can_beat_cheaper_unit_price(self):
        result = SCOPE['cheapest_stack_purchase']([
            listing(quantity=99, price=1), listing(quantity=2, price=10, tax=1)], 2)
        self.assertEqual((result['cost'], result['units']), (21, 2))

    def test_combinations_tax_and_shortage(self):
        rows = [listing(quantity=3, price=2, tax=1), listing(quantity=2, price=3, tax=1)]
        result = SCOPE['cheapest_stack_purchase'](rows, 4)
        self.assertEqual((result['cost'], result['units'], len(result['listings'])), (14, 5, 2))
        self.assertIsNone(SCOPE['cheapest_stack_purchase'](rows, 6))

    def test_optimizer_matches_exhaustive_subsets(self):
        rng = random.Random(3)
        for _ in range(100):
            rows = [listing(quantity=rng.randint(1, 8), price=rng.randint(1, 20),
                            tax=rng.randint(0, 5)) for _ in range(7)]
            needed = rng.randint(1, 30)
            feasible = []
            for flags in itertools.product((False, True), repeat=len(rows)):
                chosen = [row for row, flag in zip(rows, flags) if flag]
                units = sum(row['quantity'] for row in chosen)
                if units >= needed:
                    feasible.append((sum(row['quantity'] * row['pricePerUnit'] + row['tax']
                                         for row in chosen), units))
            actual = SCOPE['cheapest_stack_purchase'](rows, needed)
            if not feasible:
                self.assertIsNone(actual)
            else:
                self.assertEqual((actual['cost'], actual['units']), min(feasible))
                self.assertEqual(len({id(row) for row in actual['listings']}), len(actual['listings']))

    def test_worlds_never_mix_and_shortages_are_excluded(self):
        data = response({1: [listing(1, price=1), listing(2, price=20)],
                         2: [listing(2, price=30), listing(3, price=1)]})
        ranked, incomplete = SCOPE['rank_teamcraft_worlds']({1: 1, 2: 1}, [('DC', data)])
        self.assertEqual([(w['name'], w['total']) for w in ranked], [('World2', 50)])
        self.assertEqual(len(incomplete), 2)

    def test_empty_single_item_shape_and_tax_changes_winner(self):
        data = {'itemID': 1, 'listingsCount': 2,
                'listings': [listing(1, price=10, tax=5), listing(2, price=11, tax=1)]}
        ranked, _ = SCOPE['rank_teamcraft_worlds']({1: 1}, [('DC', data)])
        self.assertEqual(ranked[0]['name'], 'World2')
        self.assertEqual(SCOPE['rank_teamcraft_worlds']({1: 1}, [('DC', response({1: []}))]), ([], []))

    def test_incomplete_or_invalid_responses_fail_closed(self):
        bad_listing = listing(); bad_listing.pop('tax')
        for data in (None, {}, {'items': {}, 'unresolvedItems': [999]}, response({2: []}),
                     {'itemID': 1, 'listings': [], 'listingsCount': 1},
                     response({1: [bad_listing]})):
            with self.subTest(data=data), self.assertRaises(ValueError):
                SCOPE['rank_teamcraft_worlds']({1: 1}, [('DC', data)])

    def test_unresolved_item_prevents_complete_world(self):
        data = response({1: [listing()]})
        data['unresolvedItems'] = [2]
        ranked, incomplete = SCOPE['rank_teamcraft_worlds']({1: 1, 2: 1}, [('DC', data)])
        self.assertEqual(ranked, [])
        self.assertEqual(incomplete[0][1], [2])


class CommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_url_deleted_and_every_page_deletable_only_by_requester(self):
        ctx = make_context()
        SCOPE['message_author_map'].clear()
        data = response({i: [listing()] for i in range(1, 28)})
        with patch.dict(SCOPE, fetch_teamcraft_data=AsyncMock(return_value=('DC', data))):
            await SCOPE['search_teamcraft'](ctx, link(';'.join(f'{i},null,1' for i in range(1, 28))), ['DC'], None)
        ctx.message.delete.assert_awaited_once()
        for message in ctx.messages:
            self.assertIn(unittest.mock.call(message, 300), SCOPE['schedule_control_expiry'].call_args_list)
        self.assertEqual(len(ctx.messages), 2)
        for message in ctx.messages:
            message.add_reaction.assert_awaited_once_with('\u267b\ufe0f')
            self.assertEqual(SCOPE['message_author_map'][message.id], ctx.author.id)
            reaction = SimpleNamespace(message=message, emoji='\u267b\ufe0f')
            await SCOPE['on_reaction_add'](reaction, SimpleNamespace(id=88, bot=False))
            message.delete.assert_not_awaited()
            await SCOPE['on_reaction_add'](reaction, ctx.author)
            message.delete.assert_awaited_once()
            self.assertNotIn(message.id, SCOPE['message_author_map'])

    async def test_missing_delete_permission_still_returns_results(self):
        ctx = make_context()
        ctx.message.delete.side_effect = discord.Forbidden(SimpleNamespace(status=403, reason='Forbidden'), 'denied')
        with patch.dict(SCOPE, fetch_teamcraft_data=AsyncMock(return_value=('DC', response({1: [listing()]})))):
            await SCOPE['search_teamcraft'](ctx, link('1,null,1'), ['DC'], None)
        self.assertEqual(len(ctx.messages), 1)
        self.assertIn('World1', ctx.send.call_args.kwargs['embed'].description)

    async def test_fetch_retries_transient_status_and_requests_full_listings(self):
        class Reply:
            def __init__(self, status):
                self.status = status

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            def raise_for_status(self):
                if self.status >= 400:
                    raise aiohttp.ClientError('HTTP failure')

            async def json(self):
                return response({1: []})

        calls = []
        replies = iter([Reply(429), Reply(503), Reply(200)])
        def get(url, **kwargs):
            calls.append((url, kwargs))
            return next(replies)
        with patch.object(asyncio, 'sleep', new=AsyncMock()):
            dc, data = await SCOPE['fetch_teamcraft_data'](SimpleNamespace(get=get), 'Materia', {1: 2})
        self.assertEqual((dc, len(calls)), ('Materia', 3))
        self.assertEqual(calls[0][1]['params'], {'listings': 10000, 'entries': 0})
        self.assertEqual(data, response({1: []}))
        replies = iter([Reply(503), Reply(503), Reply(503)])
        with patch.object(asyncio, 'sleep', new=AsyncMock()), self.assertRaises(aiohttp.ClientError):
            await SCOPE['fetch_teamcraft_data'](SimpleNamespace(get=get), 'Materia', {1: 2})

    async def test_optional_region_routing_and_existing_item_path(self):
        ctx = SimpleNamespace(send=AsyncMock(), message=SimpleNamespace(delete=AsyncMock()))
        handler = AsyncMock()
        with patch.dict(SCOPE, search_teamcraft=handler):
            await SCOPE['search_item'](ctx, search_query=link('1,null,1'))
            self.assertEqual(len(handler.call_args.args[2]), 11)
            self.assertIsNone(handler.call_args.args[3])
            await SCOPE['search_item'](ctx, search_query='na ' + link('1,null,1'))
            self.assertEqual(handler.call_args.args[2], ['Aether', 'Crystal', 'Dynamis', 'Primal'])
            self.assertEqual(handler.call_args.args[3], 'NA')
            handler.reset_mock()
            with patch.dict(SCOPE, item_mapping={'egg': '1'},
                            fetch_item_data=AsyncMock(return_value={'listings': [listing()]}),
                            display_page=AsyncMock()):
                await SCOPE['search_item'](ctx, search_query='OCE egg')
                handler.assert_not_awaited()
                SCOPE['display_page'].assert_awaited_once()

    async def test_full_report_and_no_stock_report(self):
        for records, expected in (({1: [listing(quantity=2, tax=1)]}, '21 gil'),
                                  ({1: []}, 'No results')):
            ctx = make_context()
            fetch = AsyncMock(return_value=('Materia', response(records)))
            with patch.dict(SCOPE, fetch_teamcraft_data=fetch):
                await SCOPE['search_teamcraft'](ctx, link('1,null,2'), ['Materia'], 'OCE')
            result = next(call.kwargs for call in ctx.send.call_args_list if 'embed' in call.kwargs)
            self.assertIn(expected, result['embed'].description + result['embed'].footer.text)
            self.assertLess(len(result['embed']), 6000)
            report = result['embed'].description
            if records[1]:
                self.assertIn('World1 - Item 1 - 21 gil', report)
            self.assertTrue(all('file' not in c.kwargs and 'files' not in c.kwargs for c in ctx.send.call_args_list))

    async def test_errors_release_busy_state(self):
        for error in (aiohttp.ClientError(), asyncio.TimeoutError(), ValueError('Invalid data')):
            ctx = make_context()
            with patch.dict(SCOPE, fetch_teamcraft_data=AsyncMock(side_effect=error)):
                await SCOPE['search_teamcraft'](ctx, link('1,null,1'), ['Materia'], None)
            self.assertFalse(SCOPE['search_teamcraft'].busy)
            self.assertNotIn('embed', ctx.send.call_args.kwargs)

    async def test_partial_results_show_prices_and_blank_missing_items(self):
        ctx = make_context()
        data = response({1: [listing(1, quantity=2, price=10, tax=1)],
                         2: [listing(2, quantity=1, price=30, tax=1)]})
        data['unresolvedItems'] = [3]
        with patch.dict(SCOPE, fetch_teamcraft_data=AsyncMock(return_value=('DC', data))):
            await SCOPE['search_teamcraft'](ctx, link('1,null,2;2,null,4;3,null,1'), ['DC'], None)
        result = next(c.kwargs for c in ctx.send.call_args_list if 'embed' in c.kwargs)
        self.assertIn('Subtotal: 52 gil', result['embed'].footer.text)
        report = result['embed'].description
        self.assertIn('No results - Item 3 - ', report)
        self.assertIn('World2 - Item 2 - 31 gil (partial)', report)
        rows = ctx.send.call_args.kwargs['embed'].description
        self.assertIn('21 gil', rows)
        self.assertIn('31 gil', rows)
        for removed in ('retainer', 'need ', 'buy ', 'Available', '[ID', '(DC)'):
            self.assertNotIn(removed, report)
        missing = next(row for row in rows.splitlines() if 'Item 3' in row)
        self.assertNotIn('gil', missing)
        self.assertTrue(all('file' not in c.kwargs and 'files' not in c.kwargs for c in ctx.send.call_args_list))

    async def test_all_fifty_items_visible_within_discord_limits(self):
        ctx = make_context()
        data = response({i: [listing()] for i in range(1, 51)})
        with patch.dict(SCOPE, fetch_teamcraft_data=AsyncMock(return_value=('DC', data))):
            await SCOPE['search_teamcraft'](ctx, link(';'.join(f'{i},null,1' for i in range(1, 51))), ['DC'], None)
        pages = [c.kwargs['embed'] for c in ctx.send.call_args_list
                 if 'embed' in c.kwargs]
        self.assertEqual(sum(len(p.description.splitlines()) for p in pages), 50)
        self.assertTrue(all(len(p.description) < 4096 and len(p) < 6000 for p in pages))
        self.assertTrue(all('file' not in c.kwargs and 'files' not in c.kwargs for c in ctx.send.call_args_list))

    async def test_busy_and_invalid_input_do_not_fetch(self):
        ctx = make_context()
        fetch = AsyncMock()
        with patch.dict(SCOPE, fetch_teamcraft_data=fetch):
            await SCOPE['search_teamcraft'](ctx, 'invalid', ['Materia'], None)
            SCOPE['search_teamcraft'].busy = True
            try:
                await SCOPE['search_teamcraft'](ctx, link('1,null,1'), ['Materia'], None)
            finally:
                SCOPE['search_teamcraft'].busy = False
            fetch.assert_not_awaited()


class ReactionExpiryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.scope = dict(asyncio=asyncio, discord=discord,
                          bot=SimpleNamespace(user='bot-user'), message_author_map={1: 77},
                          message_pages={1: ('page',)}, reaction_cleanup_tasks=set())
        nodes = [n for n in SOURCE.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and n.name in {'expire_message_controls', 'schedule_control_expiry'}]
        exec(compile(ast.Module(body=nodes, type_ignores=[]), 'bot.py', 'exec'), self.scope)
        self.message = SimpleNamespace(id=1, remove_reaction=AsyncMock())

    async def test_timeout_removes_reactions_and_both_tracking_entries(self):
        for delay in (30, 300):
            self.scope['message_author_map'][1] = 77
            self.scope['message_pages'][1] = ('page',)
            with patch.object(asyncio, 'sleep', new=AsyncMock()) as sleep:
                await self.scope['expire_message_controls'](self.message, delay, ('recycle', 'left', 'right'))
                sleep.assert_awaited_once_with(delay)
            self.assertNotIn(1, self.scope['message_author_map'])
            self.assertNotIn(1, self.scope['message_pages'])
        self.assertEqual(self.message.remove_reaction.await_count, 6)

    async def test_deleted_or_forbidden_message_still_expires_tracking(self):
        for error in (discord.NotFound, discord.Forbidden):
            self.scope['message_author_map'][1] = 77
            self.message.remove_reaction.side_effect = error(SimpleNamespace(status=404, reason='error'), 'error')
            with patch.object(asyncio, 'sleep', new=AsyncMock()), patch('builtins.print'):
                await self.scope['expire_message_controls'](self.message, 30, ('recycle',))
            self.assertNotIn(1, self.scope['message_author_map'])

    async def test_transient_removal_failure_retries(self):
        self.message.remove_reaction.side_effect = [discord.HTTPException(
            SimpleNamespace(status=503, reason='Unavailable'), 'retry'), None]
        with patch.object(asyncio, 'sleep', new=AsyncMock()):
            await self.scope['expire_message_controls'](self.message, 30, ('recycle',))
        self.assertEqual(self.message.remove_reaction.await_count, 2)

    async def test_scheduled_cleanup_runs_and_releases_task(self):
        with patch.object(asyncio, 'sleep', new=AsyncMock()):
            self.scope['schedule_control_expiry'](self.message)
            tasks = list(self.scope['reaction_cleanup_tasks'])
            self.assertEqual(len(tasks), 1)
            await asyncio.gather(*tasks)
        self.assertFalse(self.scope['reaction_cleanup_tasks'])
        self.message.remove_reaction.assert_awaited_once_with('\u267b\ufe0f', 'bot-user')

    async def test_x_cleanup_scheduled_before_link_logging_can_fail(self):
        node = next(n for n in SOURCE.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'on_message')
        node.decorator_list = []
        schedule = unittest.mock.Mock()
        self.scope.update(re=re, requests=SimpleNamespace(get=unittest.mock.Mock(
            return_value=SimpleNamespace(ok=True)), RequestException=ConnectionError),
            schedule_control_expiry=schedule, log_link=unittest.mock.Mock(side_effect=OSError('log unavailable')))
        exec(compile(ast.Module(body=[node], type_ignores=[]), 'bot.py', 'exec'), self.scope)
        repost = SimpleNamespace(id=1, add_reaction=AsyncMock())
        source = SimpleNamespace(author=SimpleNamespace(bot=False, id=77, display_name='Tester'),
                                 content='https://x.com/test/status/123', attachments=[], delete=AsyncMock(),
                                 channel=SimpleNamespace(send=AsyncMock(return_value=repost)))
        with self.assertRaises(OSError):
            await self.scope['on_message'](source)
        schedule.assert_called_once_with(repost)


if __name__ == '__main__':
    unittest.main()
