"""Resolve only enrolled, currently reachable speakers."""

from hashlib import sha256


class RoomRoster:
    def __init__(self, sessions, chat, scope):
        self.binding = scope
        self.sessions, self.chat = sessions, chat

    def available(self):
        self.pin("pm")
        roles = {"pm": "Project manager"}
        for role, entry in self.sessions.groups[self.chat]["roster"].items():
            try:
                self.pin(role)
                roles[role] = entry["description"]
            except PermissionError:
                continue
        return roles

    def pin(self, role):
        return self.sessions.thread(self.chat, role)

    def scope(self, role):
        return sha256((self.binding(self.chat) + role).encode()).hexdigest()
