"""Send Slack-channel traffic to Slack, and IDE or workspace traffic to the local chat."""

from ondemand.ide_chat import IDE_CHANNEL, is_local_channel


class ChatRouter:
    def __init__(self, primary, ide, ide_channel: str = IDE_CHANNEL):
        self.primary = primary
        self.ide = ide
        self.ide_channel = ide_channel

    def _pick(self, channel: str):
        if channel == self.ide_channel or is_local_channel(channel):
            return self.ide
        return self.primary

    def post_message(self, channel: str, text: str, blocks, thread_ts: str | None = None) -> str:
        return self._pick(channel).post_message(channel, text, blocks, thread_ts)

    def post_ephemeral(self, channel: str, user: str, text: str, blocks, thread_ts: str | None = None) -> None:
        self._pick(channel).post_ephemeral(channel, user, text, blocks, thread_ts)

    def update_message(self, channel: str, ts: str, text: str, blocks) -> None:
        self._pick(channel).update_message(channel, ts, text, blocks)

    def reply(self, channel: str, thread_ts: str, text: str) -> str:
        return self._pick(channel).reply(channel, thread_ts, text)

    def history(self, channel: str, oldest: str) -> list[dict]:
        return self._pick(channel).history(channel, oldest)

    def member_channels(self) -> list[str]:
        lookup = getattr(self.primary, "member_channels", None)
        if lookup:
            return lookup()
        return []

    def thread_replies(self, channel: str, thread_ts: str, oldest: str) -> list[dict]:
        return self._pick(channel).thread_replies(channel, thread_ts, oldest)

    def add_reaction(self, channel: str, ts: str, name: str) -> None:
        self._pick(channel).add_reaction(channel, ts, name)

    def user_name(self, user_id: str) -> str:
        return self.primary.user_name(user_id)

    def user_label(self, user_id: str) -> str:
        lookup = getattr(self.primary, "user_label", None)
        if lookup:
            return lookup(user_id)
        return ""

    def permalink(self, channel: str, ts: str) -> str:
        return self._pick(channel).permalink(channel, ts)

    def respond(self, response_url: str, text: str, replace: bool = False) -> None:
        self.primary.respond(response_url, text, replace)
