import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from services import services


class EventTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        patcher = patch.object(services, 'DB_PATH', Path(self.temp.name) / 'db.sqlite')
        patcher.start()
        self.addCleanup(patcher.stop)
        services.start_record()

    def test_draw_is_stable_and_has_no_self_assignments(self):
        for user_id in range(1, 5):
            services.register(user_id, str(user_id))
            services.save_gift(user_id, 'gift')
        token = services.preview(10, 'draw')
        self.assertEqual(len(services.draw(10, token)), 4)
        before = [services.assignment(i) for i in range(1, 5)]
        self.assertEqual(services.draw(10, token), [])
        self.assertEqual(before, [services.assignment(i) for i in range(1, 5)])
        recipients = [int(row[1]) for row in before]
        self.assertEqual(set(recipients), set(range(1, 5)))
        self.assertTrue(all(i != recipient for i, recipient in enumerate(recipients, 1)))
        self.assertEqual(services.register(5, 'late'), 'closed')

    def test_requires_two_registered_users_and_rejects_unknown_gift(self):
        self.assertFalse(services.save_gift(99, 'gift'))
        services.register(1, 'one')
        services.save_gift(1, 'gift')
        token = services.preview(10, 'draw')
        self.assertEqual(services.draw(10, token), [])
        self.assertEqual(services.status(), (1, 1, 0))

    def test_draw_includes_users_without_wishes_as_surprises(self):
        services.register(1, 'one')
        services.save_gift(1, 'Книга')
        services.register(2, 'two')
        services.register(3, 'three')

        token = services.preview(10, 'draw')
        self.assertEqual(set(services.draw(10, token)), {1, 2, 3})
        self.assertEqual(services.status(), (3, 3, 3))
        self.assertEqual(services.assignment(1)[0], 'Книга')
        self.assertEqual(services.assignment(2)[0], 'Хочу сюрприз')
        self.assertEqual(services.assignment(3)[0], 'Хочу сюрприз')

    def test_two_users_without_wishes_can_be_drawn(self):
        services.register(1, 'one')
        services.register(2, 'two')
        token = services.preview(10, 'draw')

        self.assertEqual(set(services.draw(10, token)), {1, 2})
        self.assertEqual(services.status(), (2, 2, 2))

    def test_new_game_archives_assignments_and_allows_registration(self):
        for user_id in (1, 2):
            services.register(user_id, str(user_id))
            services.save_gift(user_id, 'gift')
        token = services.preview(10, 'draw')
        services.draw(10, token)
        self.assertFalse(services.save_gift(1, 'changed'))
        reset_token = services.preview(10, 'new_game')
        backup = services.new_game(10, reset_token)
        self.assertTrue(backup.exists())
        self.assertEqual(services.status(), (0, 0, 0))
        self.assertEqual(services.register(3, 'new'), 'registered')
        import sqlite3
        with sqlite3.connect(backup) as conn:
            self.assertEqual(conn.execute('SELECT COUNT(santa_for) FROM users').fetchone()[0], 2)

    def test_confirmation_expires_when_roster_changes(self):
        services.register(1, 'one')
        services.register(2, 'two')
        services.save_gift(1, 'gift')
        services.save_gift(2, 'gift')
        token = services.preview(10, 'draw')
        services.register(3, 'three')
        self.assertEqual(services.draw(10, token), [])
        self.assertEqual(services.status()[2], 0)

    def test_notification_retry_only_targets_pending_users(self):
        for user_id in (1, 2):
            services.register(user_id, str(user_id))
            services.save_gift(user_id, 'gift')
        token = services.preview(10, 'draw')
        services.draw(10, token)
        self.assertEqual(set(services.assigned_ids()), {1, 2})
        services.mark_notified(1)
        self.assertEqual(services.assigned_ids(), [2])

    def test_redraw_never_reuses_previous_pairs(self):
        for user_id in range(1, 5):
            services.register(user_id, str(user_id))
            services.save_gift(user_id, 'gift')
        services.draw(10, services.preview(10, 'draw'))
        first = {user_id: services.assignment(user_id)[1] for user_id in range(1, 5)}

        result = services.redraw(10, services.preview(10, 'redraw'))

        self.assertEqual(set(result), set(range(1, 5)))
        second = {user_id: services.assignment(user_id)[1] for user_id in range(1, 5)}
        self.assertTrue(all(first[user_id] != second[user_id] for user_id in first))

    def test_redraw_with_two_people_keeps_existing_pairs(self):
        for user_id in (1, 2):
            services.register(user_id, str(user_id))
        services.draw(10, services.preview(10, 'draw'))
        before = [services.assignment(user_id) for user_id in (1, 2)]

        self.assertEqual(services.redraw(10, services.preview(10, 'redraw')), [])
        self.assertEqual(before, [services.assignment(user_id) for user_id in (1, 2)])

    def test_exhausted_pair_history_keeps_latest_assignments(self):
        for user_id in (1, 2, 3):
            services.register(user_id, str(user_id))
        services.draw(10, services.preview(10, 'draw'))
        self.assertEqual(len(services.redraw(10, services.preview(10, 'redraw'))), 3)
        current = [services.assignment(user_id) for user_id in (1, 2, 3)]

        self.assertEqual(services.redraw(10, services.preview(10, 'redraw')), [])
        self.assertEqual(current, [services.assignment(user_id) for user_id in (1, 2, 3)])

    def test_new_game_still_avoids_pairs_from_previous_game(self):
        for user_id in (1, 2, 3):
            services.register(user_id, str(user_id))
        services.draw(10, services.preview(10, 'draw'))
        old_pairs = {user_id: services.assignment(user_id)[1] for user_id in (1, 2, 3)}
        services.new_game(10, services.preview(10, 'new_game'))
        for user_id in (1, 2, 3):
            services.register(user_id, str(user_id))

        self.assertEqual(len(services.draw(10, services.preview(10, 'draw'))), 3)
        self.assertTrue(all(services.assignment(user_id)[1] != old_pairs[user_id]
                            for user_id in (1, 2, 3)))
