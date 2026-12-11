"""Build brief 24, E (decision 16): docs/SETUP.md finished. Claude is required; every other piece is optional, each with
what happens without it. Grok Bot from scratch: a private inbox repo, `gh` signed in, the routine to copy (the owner's
instruction, their repo replaced by `owner/inbox`), its webhook into `.env`, and `grok_inbox_repo` in
config/settings.local.json; every grok.com step is marked to check there, with no button named. ChatGPT's safety check
runs itself. `.env.example` keeps placeholders and says the inbox repo is a setting, not a key."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SETUP = (ROOT / "docs" / "SETUP.md").read_text()
GUIDE = (ROOT / "docs" / "GUIDE.md").read_text()  # the docs refresh: using the router moved out of SETUP.md
ENV = (ROOT / ".env.example").read_text()
ROUTINE = ('A webhook fired with a JSON body. Do the work described in its "task" field. Then, without asking for '
           'approval, open a GitHub issue in the private repo owner/inbox whose title is exactly the "task_id" field and '
           'whose body is the result. Create it with a GitHub tool that creates the issue directly (on the setup this was '
           'written for, the cursor-github create_issue tool). Do NOT use any tool that shows a confirmation or Submit '
           'form; if one does, retry with the direct tool so the issue is actually created. If the task produces files '
           '(like images) that must be committed, use the authenticated gh CLI on the box to commit them. Afterward, post '
           'a brief note in this chat with the result and a link to the issue.')


def _section(title):
    return SETUP.split(f"## {title}\n", 1)[1].split("\n## ", 1)[0]


def _guide(title):
    return GUIDE.split(f"\n## {title}\n", 1)[1].split("\n## ", 1)[0]


def test_claude_is_required_and_every_other_piece_says_what_happens_without_it():
    assert "**Claude is required. Every other piece is optional.**" in SETUP
    assert "**Without it.** Nothing runs" in _section("Claude")
    for title in ("ChatGPT", "Cursor", "Grok Bot", "Jev", "Memory"):
        assert "**Without it.**" in _section(title), title


def test_without_grok_bot_x_research_and_images_come_back_and_only_meta_research_has_a_stand_in():
    # The owner, 21 Oct: x_social_pulse is Grok Bot's alone, as make_media is
    without = _section("Grok Bot").split("**Without it.** ", 1)[1].split("\n", 1)[0]
    assert without.startswith("X research and images (Make media) come back to you")
    assert 'Meta research goes to ChatGPT (or Claude)' in without and '"done without Meta"' in without
    assert "X and Meta research goes to" not in SETUP and "done without X" not in SETUP


def test_grok_bot_from_scratch_with_the_routine_word_for_word():
    grok = _section("Grok Bot")
    assert ROUTINE in grok
    for step in ("private repository", "gh auth login", "gh auth status", "with a webhook trigger", "GROK_WEBHOOK_URL=",
                 "GROK_WEBHOOK_KEY=", '{"grok_inbox_repo": "owner/inbox"}', "config/settings.local.json",
                 "open issues and commit files"):
        assert step in grok, step
    grok_steps = [line for line in grok.splitlines() if "grok.com" in line]
    assert grok_steps and all("Check on grok.com" in line for line in grok_steps[1:])   # each step checks there
    assert not re.search(r"(click|press|tap) ", grok, re.IGNORECASE)                 # no button named


def test_chatgpts_safety_check_runs_itself():
    assert "ChatGPT's safety check runs itself" in _section("ChatGPT")


def test_env_example_holds_placeholders_only_and_says_the_inbox_repo_is_a_setting():
    values = [line.split("=", 1)[1] for line in ENV.splitlines() if "=" in line and not line.startswith("#")]
    assert values and all(v == '""' for v in values)
    assert "inbox repository is a setting, not a key: grok_inbox_repo in config/settings.local.json" in ENV


# ---------- brief 26 (decision 16): Projects ----------

def test_the_guide_has_a_projects_section_with_both_ways_in_and_the_root():
    text = _guide("Projects")
    assert "**New project, on the page.**" in text and "`+`" in text  # on the page
    assert "sr project new" in text and "sr project add" in text      # in Terminal
    assert "`projects_root`" in text and "`~/Projects`" in text and "config/settings.local.json" in text
    assert "--dry-run" in text and "-- '" in text                      # the notes in quotes after --
    # brief 28: with git, Claude changes a copy and the folder is touched only by a land; without it, HANDOFF.md is all
    assert "Claude's build calls work there" in text and "Built in text" in text  # lift brief 2 and "never touched until you land" in text and "handoff only" in GUIDE


def test_the_projects_section_names_no_real_folder():
    assert "/Users/" not in _guide("Projects")


def test_the_features_name_new_project():
    readme = (ROOT / "docs" / "FEATURES.md").read_text()  # the short README (10 Dec): the full list moved here
    section = readme.split("## Work on a project\n", 1)[1].split("\n## ", 1)[0]
    assert "New project" in section and "`sr project new`" in section


# ---------- brief 27 (decision 15): the Memory switch ----------

def test_the_memory_section_explains_on_and_off_and_the_light():
    text = _section("Memory")
    assert "saves anything delivered while the store was down" in text and "while it was off" not in text
    assert "**On and off.** The switch in Settings → Memory turns memory on or off for this Mac." in text
    assert "`sr memory on`" in text and "`sr memory off`" in text
    assert "not even after you turn it back on" in text and "`HANDOFF.md` still goes with its tasks" in text
    ready = text.split("**Ready on the page.**", 1)[1]
    for word in ('"online"', '"ready"', '"starting"', '"off"', '"Not installed"'):
        assert word in ready, word


def test_the_features_say_memory_can_be_switched_off_in_settings():
    readme = (ROOT / "docs" / "FEATURES.md").read_text()
    line = next(l for l in readme.splitlines() if "Hindsight" in l and l.lstrip().startswith("-"))
    assert "switched off in Settings → Memory" in line


# ---------- brief 28 (decision 21): the README's project clause, and the line that stays true ----------

def test_the_features_say_how_a_project_with_git_changes_and_who_writes_there():
    readme = (ROOT / "docs" / "FEATURES.md").read_text()
    section = readme.split("## Work on a project\n", 1)[1].split("\n## ", 1)[0]
    assert "Claude changes a copy of its files" in section and "land the checked change as one commit" in section
    assert "The router writes only a project's handoff notes" not in readme  # false since brief 28
    safety = readme.split("## Safety\n", 1)[1].split("\n## ", 1)[0]
    assert "No agent writes in your projects" in safety and "only what you land" in safety and "never rewrites git history" in safety


def test_the_guide_says_any_kind_of_file_goes_into_a_project():
    text = _guide("Projects")
    assert "Any kind of file goes in" in text and "a name starting with a dot" in text


def test_commands_says_what_the_keychain_check_does_and_never_touches():
    """MCP brief 0, row 3: the three sandbox checks also prove a command can't read the keychain."""
    words = _section("Commands")
    assert "**The keychain check.**" in words
    for part in ("one throwaway item", "`sr-keychain-canary-", "unlocks nothing", "removes it",
                 "passes only when that read is refused", "never reads, lists or changes any other item",
                 "tried again after an hour"):
        assert part in words, part
