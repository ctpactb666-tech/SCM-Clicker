"""Regression: topics panel should never fail on Markdown-like DB values."""
import asyncio
import unittest
from html.parser import HTMLParser
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import handlers


SUMMARY = {
    'status': 'not_configured',
    'total': 0, 'dealers': 0, 'sponsors': 0,
    'guests': 0, 'guest_candidates': 0, 'pending_receipts': 0,
}
LIMITS = {'donat': 15, 'ruby': 4, 'guest': 3}


class StrictTelegramTopicHTMLParser(HTMLParser):
    """Ensure the generated markup consists only of our intended tags."""
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.open_tags = []

    def handle_starttag(self, tag, attrs):
        if tag not in ('b', 'code') or attrs:
            raise AssertionError(f'Unexpected HTML tag: {tag}')
        self.open_tags.append(tag)

    def handle_endtag(self, tag):
        if not self.open_tags or self.open_tags.pop() != tag:
            raise AssertionError(f'Unbalanced HTML tag: {tag}')


class CollectionTopicsScreenTests(unittest.TestCase):
    def test_unconfigured_slot_and_unsafe_fields_render_safely(self):
        summary = dict(SUMMARY, status="not_configured<& *_bad")
        text = handlers.build_collection_topics_text(
            -100111, 42, None, None, None, False,
            summary, LIMITS, 'Europe/Moscow & <test>_*',
        )
        self.assertIn('статус not_configured&lt;&amp; *_bad', text)
        self.assertIn('(Europe/Moscow &amp; &lt;test&gt;_*)', text)
        self.assertIn('<code>-100111/42</code>', text)
        self.assertIn('<code>None/None</code>', text)
        self.assertIn('<b>ТОПИКИ СБОРОВ</b>', text)
        parser = StrictTelegramTopicHTMLParser()
        parser.feed(text)
        parser.close()
        self.assertEqual(parser.open_tags, [])

    def test_real_screen_uses_html_with_all_existing_buttons(self):
        fake = SimpleNamespace(
            chat=SimpleNamespace(type='private'),
            from_user=SimpleNamespace(id=1234567),
            answer=AsyncMock(),
        )
        db = MagicMock()
        db.get_collection_summary.return_value = dict(SUMMARY)
        db.get_collection_two_limits.return_value = dict(LIMITS)
        db.get_collection_two_time.return_value = None
        db.get_collection_two_auto_open.return_value = False

        with patch.object(handlers, 'is_super_admin', return_value=True), \
             patch.object(handlers, 'get_welcome_chat_id', return_value=-100111), \
             patch.object(handlers, 'get_welcome_topic_id', return_value=101), \
             patch.object(handlers, 'get_collection_two_topic', return_value=(-100222, 202)), \
             patch.object(handlers, 'Database') as database_cls:
            database_cls.return_value.__enter__.return_value = db
            asyncio.run(handlers.admin_collection_topics(fake))

        fake.answer.assert_awaited_once()
        args, kwargs = fake.answer.await_args
        self.assertEqual(kwargs['parse_mode'], 'HTML')
        self.assertIn('not_configured', args[0])
        expected = [
            'admin_bind_collection_two', 'collection_two_add_participant',
            'collection_two_set_tariffs', 'collection_two_set_limits',
            'collection_two_set_time', 'scm2_auto_open_menu',
            'collection_two_status_menu', 'collection_two_guest_candidates',
            'collection_two_pending_receipts', 'collection_two_archive',
            'admin_bind_welcome_room',
        ]
        callbacks = [
            button.callback_data
            for row in kwargs['reply_markup'].inline_keyboard
            for button in row
        ]
        self.assertEqual(callbacks, expected)


if __name__ == '__main__':
    unittest.main()
