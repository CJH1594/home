import asyncio, json, os, pathlib, subprocess, sys, uuid
def arguments(program, thread):
    return [str(program), "resume", "--remote", "unix://", "--no-alt-screen", str(uuid.UUID(thread)), "--yolo",
            "-c", 'tui.status_line=["model-with-reasoning","current-dir","thread-name","session-id"]',
            "-c", 'tui.keymap.chat.toggle_voice="f8"']
def herdr(*args):
    if os.getenv("HERDR_ENV") != "1": raise PermissionError("Herdr unavailable")
    try: return subprocess.check_output(["herdr", *args], timeout=3, stderr=subprocess.DEVNULL)
    except subprocess.SubprocessError as exc: raise PermissionError("Home terminal unavailable") from exc
class AlexCall:
    def __init__(self, thread, program, root, *, stop_voice):
        self.thread, self.program, self.root, self.stop_voice = str(uuid.UUID(thread)), program, root, stop_voice
    def target(self):
        agent = json.loads(herdr("agent", "get", "alex"))["result"]["agent"]
        pane = agent["pane_id"]
        info = json.loads(herdr("pane", "process-info", "--pane", pane))["result"]["process_info"]
        procs, pid = info["foreground_processes"], info["foreground_process_group_id"]
        if (agent.get("name") != "alex" or agent["agent"] != "codex" or agent["foreground_cwd"] != str(self.root)
                or agent["terminal_title_stripped"] != "Alex · Home | home" or len(procs) != 1
                or procs[0]["pid"] != pid or procs[0]["argv"] != arguments(self.program, self.thread)):
            raise PermissionError("Wrong Home terminal")
        lines = herdr("pane", "read", pane, "--lines", "2").decode().strip().splitlines()
        if lines and "? for shortcuts" in lines[-1]: lines.pop()
        footer = lines[-1].strip().removesuffix(" · Main [default]") if lines else ""
        if not footer.endswith(" · Alex · Home · " + self.thread) or any(" · ~/home · " in s for s in lines[:-1]):
            raise PermissionError("Home session not visible")
        return pane, pid
    async def terminal(self, path, hangup):
        pane, pid = await asyncio.to_thread(self.target)
        busy = await asyncio.to_thread(subprocess.run, ["/usr/bin/pgrep", "-P", str(pid)], capture_output=True)
        if busy.returncode != 1: raise PermissionError("Home client busy")
        with (self.program.parents[1] / f"phone-{pid}").open("x") as marker: marker.write(path)
        await asyncio.to_thread(herdr, "agent", "send-keys", pane, "f8")
        await hangup.wait()
        await self.stop_voice()
if __name__ == "__main__":
    sys.path.insert(0, str(root := pathlib.Path(__file__).resolve().parents[2]))
    from homecore.telegram_dm_client.listen import binding
    binary = root / ".cache/voice-home/bin/codex"
    if pathlib.Path.cwd() != root or binary.resolve() != binary or os.getenv("HERDR_ENV") != "1": sys.exit("Wrong Home launch context")
    os.execv(binary, arguments(binary, binding("home")[0]["thread_id"]))
