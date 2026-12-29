import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.bot.helper import signup_review


class SignupReviewTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        database = patch.object(signup_review, "DATABASE", str(Path(directory.name) / "reviews.db"))
        database.start()
        self.addCleanup(database.stop)
        self.role = SimpleNamespace(name="Member")
        self.guild = SimpleNamespace(id=10, owner_id=20, unavailable=False)
        self.member = SimpleNamespace(id=30, guild=self.guild)
        self.owner_dm = AsyncMock(return_value=SimpleNamespace(id=40))
        self.member_dm = AsyncMock()
        self.bot = SimpleNamespace(
            get_guild=lambda _: self.guild,
            fetch_user=AsyncMock(side_effect=lambda user_id: SimpleNamespace(
                send=self.owner_dm if user_id == self.guild.owner_id else self.member_dm
            )),
        )

    async def test_records_review_after_sending_owner_dm(self):
        with patch.object(signup_review, "approval_role", return_value=self.role):
            signup_review.record_signup(self.member, "Example")
            await signup_review.send_reviews(self.bot)
            await signup_review.send_reviews(self.bot)
        self.owner_dm.assert_awaited_once()
        self.member_dm.assert_awaited_once()
        with closing(signup_review.queue()) as connection:
            self.assertEqual(connection.execute("SELECT message_id FROM reviews").fetchone()[0], 40)

    async def test_only_owner_can_approve_once(self):
        with patch.object(signup_review, "approval_role", return_value=self.role):
            signup_review.record_signup(self.member, "Example")
            await signup_review.send_reviews(self.bot)
        interaction = SimpleNamespace(
            client=self.bot, guild_id=None, user=self.member,
            message=SimpleNamespace(id=40, content="Review", edit=AsyncMock()),
            response=AsyncMock(), followup=AsyncMock(),
        )
        with patch.object(signup_review, "grant_role", new_callable=AsyncMock, return_value=None) as grant:
            view = signup_review.SignupReview()
            await view.review(interaction, True)
            grant.assert_not_awaited()
            interaction.user = SimpleNamespace(id=self.guild.owner_id)
            await view.review(interaction, True)
            await view.review(interaction, True)
            grant.assert_awaited_once()
        self.assertEqual(self.member_dm.await_count, 2)

    async def test_denial_does_not_grant_role(self):
        with patch.object(signup_review, "approval_role", return_value=self.role):
            signup_review.record_signup(self.member, "Example")
            await signup_review.send_reviews(self.bot)
        interaction = SimpleNamespace(
            client=self.bot, guild_id=None, user=SimpleNamespace(id=self.guild.owner_id),
            message=SimpleNamespace(id=40, content="Review", edit=AsyncMock()),
            response=AsyncMock(), followup=AsyncMock(),
        )
        with patch.object(signup_review, "grant_role", new_callable=AsyncMock) as grant:
            await signup_review.SignupReview().review(interaction, False)
            grant.assert_not_awaited()
        self.assertIn("still use your Jellyfin", self.member_dm.await_args.args[0])
