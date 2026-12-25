import json

import pytest

from backseat.brain import Decision, system_prompt, user_text
from backseat.chat import ChatMessage
from backseat.config import Persona, load
from backseat.plugins import load as load_plugins
from backseat.plugins.followup import Followup
from backseat.plugins.live_reminder import LiveReminder
from backseat.plugins.regulars import Regulars
from test_core import frame, rig, step


def test_config_reads_plugins_and_moves_old_lesson_keys(tmp_path):
    path = tmp_path / "c.toml"
    path.write_text('[director]\nlesson_every = 99.0\n[plugins]\nenabled = ["german"]\n'
                    '[plugins.german]\nlevel = "B1"\n', encoding="utf-8")
    cfg = load(path)
    assert cfg.plugins.enabled == ["german"]
    assert cfg.plugins.settings["german"] == {"every": 99.0, "level": "B1"}


def test_unknown_plugin_is_an_error():
    with pytest.raises(ValueError, match="unknown plugin"):
        load_plugins(["nope"], {})


def test_plugin_rules_go_into_the_prompt():
    plugins = load_plugins(["german", "chatgpt"], {})
    p = system_prompt(Persona(), [x.prompt for x in plugins])
    assert '- "lesson":' in p and '- "advice":' in p
    assert '- "lesson":' not in system_prompt(Persona())


def test_without_the_german_plugin_there_are_no_lessons():
    director, clock, sampler, *_ = rig(talk="active", plugins=[], engage_every=0)
    sampler.frames.append(frame(clock.now))
    clock.now += 10_000
    assert director.trigger() is None


# live_reminder

def reminder_rig(**settings):
    plugin = LiveReminder(settings)
    director, clock, sampler, inbox, brain, stage = rig(talk="comments", plugins=[plugin], engage_every=0)
    return plugin, director, clock, brain


def test_reminds_when_obs_is_not_streaming_then_repeats():
    plugin, director, clock, brain = reminder_rig(first_after=60.0, every=300.0)
    plugin.update(False, clock.now)
    clock.now += 30
    assert director.trigger() is None  # give them a minute to press Start Streaming
    clock.now += 31
    assert director.trigger() == "reminder"
    assert step(director)
    assert brain.moments[-1].frames == [] and "not streaming" in brain.moments[-1].ask
    clock.now += 100
    assert director.trigger() is None
    clock.now += 201
    assert director.trigger() == "reminder"


def test_no_reminder_while_live_or_when_obs_is_unreachable():
    plugin, director, clock, _ = reminder_rig()
    for state in (True, None):
        plugin.update(state, clock.now)
        clock.now += 10_000
        assert director.trigger() is None


def test_going_live_resets_the_reminder():
    plugin, director, clock, _ = reminder_rig(first_after=60.0)
    plugin.update(False, clock.now)
    clock.now += 61
    assert step(director)
    plugin.update(True, clock.now)
    plugin.update(False, clock.now)
    clock.now += 30
    assert director.trigger() is None  # a fresh grace period after the stream stops


def test_reminder_says_nothing_when_off():
    plugin, director, clock, brain = reminder_rig(first_after=0.0)
    director.cfg.talk = "off"
    plugin.update(False, clock.now)
    clock.now += 100
    assert not step(director) and brain.moments == []


# regulars

class Wall:
    def __init__(self):
        self.now = 1_700_000_000.0

    def __call__(self):
        return self.now


def test_regulars_are_remembered_across_runs_and_welcomed_back(tmp_path):
    wall = Wall()
    path = tmp_path / "viewers.json"
    first = Regulars({"file": str(path)}, wall=wall)
    director, clock, sampler, inbox, brain, _ = rig(talk="comments", plugins=[first])
    clock.now += 10
    inbox.add([ChatMessage("Lena", "hi")])
    assert step(director)
    assert json.loads(user_text(brain.moments[-1]))["viewers_you_know"] == [{"name": "Lena", "new": True}]
    first.remember("Lena", "advised going left")

    wall.now += 3 * 86400  # a new stream, three days later
    second = Regulars({"file": str(path)}, wall=wall)
    director, clock, sampler, inbox, brain, _ = rig(talk="comments", plugins=[second])
    clock.now += 10
    inbox.add([ChatMessage("lena", "back again")])
    assert step(director)
    known = json.loads(user_text(brain.moments[-1]))["viewers_you_know"]
    assert known == [{"name": "Lena", "back": True, "streams_before": 1, "last_seen": "3 days ago",
                      "notes": ["advised going left"]}]
    clock.now += 100
    brain.decision = Decision(True, "Good to see you, Lena.", "happy")
    inbox.add([ChatMessage("lena", "again")])
    assert step(director)
    assert "viewers_you_know" not in json.loads(user_text(brain.moments[-1]))  # welcomed once per stream
    assert json.loads(path.read_text(encoding="utf-8"))["lena"]["messages"] == 3


def test_forget_removes_a_viewer(tmp_path):
    path = tmp_path / "viewers.json"
    plugin = Regulars({"file": str(path)})
    plugin.on_chat([ChatMessage("Lena", "hi")], 0)
    plugin.on_chat([ChatMessage("Lena", "!forget")], 1)
    plugin.on_chat([ChatMessage("Lena", "more")], 2)
    assert "lena" not in json.loads(path.read_text(encoding="utf-8"))


# followup

def followup_rig(**settings):
    plugin = Followup(settings)
    director, clock, sampler, inbox, brain, stage = rig(talk="comments", plugins=[plugin], engage_every=90.0)
    sampler.frames.append(frame(clock.now))
    inbox.viewers = 3
    return plugin, director, clock, inbox, brain


def test_answers_to_her_question_are_followed_up_and_credited():
    plugin, director, clock, inbox, brain = followup_rig(check_after=60.0)
    clock.now += 91
    brain.decision = Decision(True, "Chat, left or right?", "happy")
    assert step(director) and brain.moments[-1].trigger == "engage"
    clock.now += 20
    inbox.add([ChatMessage("Lena", "go left"), ChatMessage("Lena", "really")])
    brain.decision = Decision(True, "Left it is, Lena!", "happy")
    assert step(director)
    assert json.loads(user_text(brain.moments[-1]))["answering_your_question"] == "Chat, left or right?"
    assert len(plugin.waiting) == 1  # one answer per viewer
    clock.now += 61
    assert director.trigger() == "followup"
    brain.decision = Decision(True, "Lena called it, left worked out.", "happy")
    assert step(director)
    ask = brain.moments[-1].ask
    assert "Lena" in ask and "go left" in ask and "Chat, left or right?" in ask
    assert not plugin.waiting


def test_chat_long_after_the_question_is_not_an_answer():
    plugin, director, clock, inbox, brain = followup_rig()
    clock.now += 91
    assert step(director)
    clock.now += 500
    brain.decision = Decision(True, "Thanks Lena!", "happy")
    inbox.add([ChatMessage("Lena", "nice stream")])
    assert step(director)
    assert not plugin.waiting


def test_stale_answers_are_dropped():
    plugin, director, clock, inbox, brain = followup_rig(give_up=600.0)
    clock.now += 91
    assert step(director)
    clock.now += 10
    brain.decision = Decision(True, "Left, noted Lena.", "happy")
    inbox.add([ChatMessage("Lena", "go left")])
    assert step(director)
    clock.now += 601
    plugin.wants(clock.now)
    assert not plugin.waiting


def test_followup_notes_the_advice_for_regulars(tmp_path):
    regulars = Regulars({"file": str(tmp_path / "v.json")})
    plugin = Followup()
    director, clock, sampler, inbox, brain, _ = rig(talk="comments", plugins=[regulars, plugin], engage_every=90.0)
    sampler.frames.append(frame(clock.now))
    inbox.viewers = 3
    clock.now += 91
    brain.decision = Decision(True, "Chat, left or right?", "happy")
    assert step(director)
    clock.now += 10
    brain.decision = Decision(True, "Left, noted Lena.", "happy")
    inbox.add([ChatMessage("Lena", "go left")])
    assert step(director)
    assert regulars.viewers["lena"]["notes"] == ['when asked "Chat, left or right?", advised "go left"']
