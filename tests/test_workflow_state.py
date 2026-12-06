import re
from pathlib import Path


WORKFLOW = Path(__file__).parents[1] / ".github" / "workflows" / "news_feed.yml"


def _step_block(contents: str, marker: str) -> str:
    start = contents.index(marker)
    start = contents.rfind("      - ", 0, start)
    end = contents.find("\n      - ", start + 1)
    return contents[start:] if end < 0 else contents[start:end]


def test_workflow_keeps_github_schedule_as_two_hour_backup():
    contents = WORKFLOW.read_text(encoding="utf-8")
    assert 'cron: "37 */2 * * *"' in contents


def test_workflow_restores_and_saves_both_persistent_state_files():
    contents = WORKFLOW.read_text(encoding="utf-8")
    restore = _step_block(contents, "uses: actions/cache/restore@")
    save = _step_block(contents, "name: Save persistent state")

    for block in (restore, save):
        assert "state/seen.json" in block
        assert "state/discovery.json" in block
        assert "state/correlation.json" in block
        assert "state/intelligence_outbox.json" in block


def test_workflow_uses_branch_scoped_content_keys_and_immutable_cache_pattern():
    contents = WORKFLOW.read_text(encoding="utf-8")
    restore = _step_block(contents, "uses: actions/cache/restore@")
    save = _step_block(contents, "name: Save persistent state")
    assert re.search(r"actions/cache/restore@[0-9a-f]{40}", restore)
    assert "id: state_cache" in restore
    assert "key: xrp-state-${{ github.ref_name }}-v1-restore" in restore
    assert "Never use a permanent bootstrap key" in restore
    assert re.search(r"actions/cache/save@[0-9a-f]{40}", save)
    assert "github.run_attempt" not in contents
    assert "cancel-in-progress: false" in contents
    assert "group: xrp-intelligence-feed" in contents
    assert "github.event_name == 'workflow_dispatch' && !inputs.dry_run" in save
    assert "id: feed" in contents

def test_state_restore_follows_tests_and_precedes_execution_without_dependency_cache():
    contents = WORKFLOW.read_text(encoding="utf-8")
    restore_at = contents.index("uses: actions/cache/restore@")
    setup_at = contents.index("uses: actions/setup-python@")
    install_at = contents.index("python -m pip install -r requirements.txt")
    app_at = contents.index("python main.py")
    save_at = contents.index("uses: actions/cache/save@")
    assert setup_at < install_at < restore_at < app_at < save_at
    assert "python -m pytest" not in contents
    assert "requirements-dev.txt" not in contents
    assert "cache: pip" not in contents

def test_workflow_skips_full_enrichment_on_push_but_keeps_scheduled_live_mode():
    contents = WORKFLOW.read_text(encoding="utf-8")
    run = _step_block(contents, "run: python main.py")
    assert "INTELLIGENCE_ENABLED: ${{ github.event_name != 'push' }}" in run
    assert "INTELLIGENCE_PUBLISH: ${{ (github.event_name == 'schedule' || (github.event_name == 'workflow_dispatch' && !inputs.dry_run)) && 'true' || 'false' }}" in run
    assert 'INTELLIGENCE_TEST_ONLY: "false"' in run
    assert "publish_intelligence_test:" not in contents
    assert "verify_intelligence_test_result:" not in contents
    assert "intelligence_test_confirmation:" not in contents
    assert "Validate isolated one-event request" not in contents
    assert "dry_run:" in contents and "default: true" in contents
    assert 'OLLAMA_ENDPOINT: "http://127.0.0.1:11434/api/chat"' in run
    assert 'OLLAMA_MODEL: "qwen2.5:3b"' in run

def test_workflow_prepares_ollama_before_feed_execution():
    contents = WORKFLOW.read_text(encoding="utf-8")
    ollama = contents.index("name: Ensure intelligence model is available")
    app = contents.index("run: python main.py")
    install = _step_block(contents, "name: Install Ollama")
    assert "max-time 300" in install
    assert "releases/download/v0.40.3/ollama-linux-amd64.tar.zst" in install
    assert "sha256sum --check" in install
    assert "curl --connect-timeout 15 --max-time 120 -fsSL https://ollama.com/install.sh | sh" not in install
    assert "name: Install Ollama" in contents
    assert "name: Start Ollama" in contents
    assert "sudo systemctl stop ollama || true" in contents
    assert 'OLLAMA_MODELS="$OLLAMA_MODELS" ollama serve' in contents
    assert "name: Ensure intelligence model is available" in contents
    assert "already available from the restored model cache" in contents
    assert ollama < app
    assert "ollama-${{ runner.os }}-qwen2.5-3b-v1" in contents


def test_workflow_runs_real_intelligence_inference_before_feed():
    contents = WORKFLOW.read_text(encoding="utf-8")
    app = contents.index("run: python main.py")
    assert "name: Ensure intelligence model is available" in contents
    assert "name: Start Ollama" in contents
    assert contents.index("name: Ensure intelligence model is available") < app
    assert "Validate intelligence inference" not in contents
    assert "verify_intelligence_test_result" not in contents
    assert "python -m pytest" not in contents

def test_workflow_sets_intelligence_min_score_to_relevance_threshold():
    contents = WORKFLOW.read_text(encoding="utf-8")
    assert 'INTELLIGENCE_MIN_SCORE: "30"' in contents



def test_source_changes_trigger_safe_shadow_validation_without_state_saves():
    contents = WORKFLOW.read_text(encoding="utf-8")
    trigger = contents.split("  schedule:", 1)[0]
    assert "  push:" in trigger and "      - main" in trigger
    for path in (".github/workflows/news_feed.yml", "config/**", "discovery/**", "storage/**", "intelligence/**", "main.py"):
        assert f'      - "{path}"' in trigger
    run = _step_block(contents, "run: python main.py")
    assert "DISCORD_DRY_RUN: ${{ github.event_name != 'schedule' && (github.event_name != 'workflow_dispatch' || inputs.dry_run) }}" in run
    assert "INTELLIGENCE_PUBLISH: ${{ (github.event_name == 'schedule' || (github.event_name == 'workflow_dispatch' && !inputs.dry_run)) && 'true' || 'false' }}" in run
    assert "publish_intelligence_test:" not in contents
    save = _step_block(contents, "name: Save persistent state")
    assert "github.event_name == 'workflow_dispatch' && !inputs.dry_run" in save
    assert "id: feed" in run

def test_weekly_digest_restores_with_the_same_paths_and_key_pattern_as_the_feed():
    """GitHub cache versions are derived from the path list: a different list never hits."""
    import re
    from pathlib import Path

    def block(name, marker):
        text = Path(f".github/workflows/{name}").read_text(encoding="utf-8")
        start = text.index(marker)
        return text[start:start + 1500]

    def paths(section):
        return re.search(r"path: \|\n((?:\s+state/\S+\n)+)", section).group(1).split()

    feed = block("news_feed.yml", "- name: Restore persistent state")
    digest = block("weekly_digest.yml", "- name: Restore persistent state")
    assert paths(digest) == paths(feed)
    assert "-bootstrap" not in digest
    assert "key: xrp-state-${{ github.ref_name }}-v1-restore" in digest
    assert "xrp-state-${{ github.ref_name }}-v1-\n" in digest



def test_intelligence_quarantine_uses_separate_cache_without_changing_shared_state_paths():
    contents = WORKFLOW.read_text(encoding="utf-8")
    shared_restore = _step_block(contents, "name: Restore persistent state")
    shared_save = _step_block(contents, "name: Save persistent state")
    quarantine_restore = _step_block(contents, "name: Restore intelligence quarantine")
    quarantine_save = _step_block(contents, "name: Save intelligence quarantine")

    assert "state/intelligence_quarantine.json" not in shared_restore
    assert "state/intelligence_quarantine.json" not in shared_save
    assert "state/intelligence_quarantine.json" in quarantine_restore
    assert "state/intelligence_quarantine.json" in quarantine_save
    assert "xrp-intelligence-quarantine-${{ github.ref_name }}-v1-restore" in quarantine_restore
    assert "xrp-intelligence-quarantine-${{ github.ref_name }}-v1-${{ github.run_id }}-" in quarantine_save
    assert "state/intelligence_quarantine.json" in contents.split("for name in (", 1)[1].split("):", 1)[0]

def test_intelligence_delivery_history_uses_separate_cache_without_invalidating_shared_state():
    contents = WORKFLOW.read_text(encoding="utf-8")
    shared_restore = _step_block(contents, "name: Restore persistent state")
    shared_save = _step_block(contents, "name: Save persistent state")
    ledger_restore = _step_block(contents, "name: Restore intelligence delivery history")
    ledger_save = _step_block(contents, "name: Save intelligence delivery history")

    assert "state/intelligence_delivery_history.json" not in shared_restore
    assert "state/intelligence_delivery_history.json" not in shared_save
    assert "state/intelligence_delivery_history.json" in ledger_restore
    assert "state/intelligence_delivery_history.json" in ledger_save
    assert "xrp-intelligence-delivery-history-${{ github.ref_name }}-v1-restore" in ledger_restore
    assert "xrp-intelligence-delivery-history-${{ github.ref_name }}-v1-${{ github.run_id }}-" in ledger_save


def test_launch_queue_reset_workflow_is_manual_guarded_and_cache_compatible():
    from pathlib import Path

    workflow = Path(".github/workflows/clean_intelligence_launch_queue.yml").read_text(encoding="utf-8")
    feed = WORKFLOW.read_text(encoding="utf-8")

    assert "workflow_dispatch:" in workflow
    assert "apply_reset:" in workflow
    assert "default: false" in workflow
    assert "CLEAN-INTELLIGENCE-QUEUE" in workflow
    assert "if: inputs.apply_reset && steps.state_cache.outputs.cache-matched-key == ''" in workflow
    assert "group: xrp-intelligence-feed-stateful" in workflow
    assert "cancel-in-progress: false" in workflow
    assert "python scripts/clean_intelligence_launch_queue.py" in workflow
    assert "python main.py" not in workflow
    assert "DISCORD_WEBHOOK_URL" not in workflow

    restore = _step_block(workflow, "name: Restore persistent state")
    save = _step_block(workflow, "name: Save persistent state")
    feed_restore = _step_block(feed, "name: Restore persistent state")
    feed_save = _step_block(feed, "name: Save persistent state")

    def paths(section):
        return re.search(r"path: \|\n((?:\s+state/\S+\n)+)", section).group(1).split()

    assert paths(restore) == paths(feed_restore)
    assert paths(save) == paths(feed_save)
    assert "key: xrp-state-${{ github.ref_name }}-v1-restore" in restore
    assert "key: xrp-state-${{ github.ref_name }}-v1-${{ hashFiles('state/seen.json', 'state/discovery.json', 'state/correlation.json', 'state/intelligence.json', 'state/intelligence_outbox.json', 'state/outbox.json', 'state/delivery_history.json') }}" in save
    assert "state/intelligence_delivery_history.json" in workflow
    assert "state/intelligence_quarantine.json" in workflow
    assert "steps.clean_queue.outcome == 'success'" in save
    assert workflow.index("name: Count restored queue entries") < workflow.index("name: Archive and clear active queue")
    assert workflow.index("name: Save intelligence quarantine") < workflow.index("name: Save persistent state")
    assert "steps.queue_preflight.outputs.pending != '0'" in save



def test_workflow_previews_quarantined_intelligence_on_diagnostic_runs():
    contents = WORKFLOW.read_text(encoding="utf-8")
    assert "Preview quarantined intelligence events (read-only)" not in contents
    assert "inputs.preview_intelligence" not in contents
    assert "publish_intelligence_test" not in contents
    assert "state/intelligence_quarantine.json" in contents

def test_fresh_start_reset_workflow_is_preview_first_archived_and_stateful():
    from pathlib import Path

    workflow = Path(".github/workflows/fresh_start_launch_reset.yml").read_text(encoding="utf-8")
    script = Path("scripts/fresh_start_launch_reset.py").read_text(encoding="utf-8")

    assert "workflow_dispatch:" in workflow
    assert "default: false" in workflow
    assert "FRESH-START-XRP-INTELLIGENCE" in workflow
    assert "group: xrp-intelligence-feed-stateful" in workflow
    assert "cancel-in-progress: false" in workflow
    assert "cache-matched-key" in workflow
    assert "actions/upload-artifact@" in workflow
    assert "retention-days: 90" in workflow
    assert "python scripts/fresh_start_launch_reset.py --verify-empty" in workflow
    assert "No Discord messages were sent." in workflow
    assert "JsonIntelligenceQuarantineState" in script
    assert "quarantine audit records changed during reset" in script
    assert "def fresh_start_reset" in script


def test_all_state_mutating_workflows_share_the_stateful_feed_lock():
    from pathlib import Path

    paths = (
        ".github/workflows/clean_intelligence_launch_queue.yml",
        ".github/workflows/quarantine_stale_intelligence_queue.yml",
        ".github/workflows/quarantine_intelligence_event.yml",
        ".github/workflows/fresh_start_launch_reset.yml",
    )
    for path in paths:
        workflow = Path(path).read_text(encoding="utf-8")
        assert "group: xrp-intelligence-feed-stateful" in workflow, path
        assert "cancel-in-progress: false" in workflow, path



def test_persistent_state_saves_are_not_skipped_by_model_cache_save_failure():
    contents = WORKFLOW.read_text(encoding="utf-8")
    persistent_steps = (
        "name: Save persistent state",
        "name: Check intelligence delivery history",
        "name: Save intelligence delivery history",
        "name: Check intelligence quarantine",
        "name: Save intelligence quarantine",
    )
    for marker in persistent_steps:
        block = _step_block(contents, marker)
        condition = next((line.strip() for line in block.splitlines() if line.strip().startswith("if:")), "")
        assert "!cancelled()" in condition, marker
        assert "success()" not in condition, marker

    assert "steps.feed.outcome == 'success'" in _step_block(contents, "name: Save persistent state")
    assert "steps.feed.outcome == 'success'" in _step_block(contents, "name: Check intelligence delivery history")
    assert "steps.feed.outcome == 'success'" in _step_block(contents, "name: Check intelligence quarantine")


def test_state_has_durable_branch_backup_and_snapshot_is_last_step():
    contents = WORKFLOW.read_text(encoding="utf-8")
    recover = _step_block(contents, "name: Recover missing state from bot-state branch")
    snapshot = _step_block(contents, "name: Snapshot state to bot-state branch")
    assert 'if [ ! -f "state/$f" ]' in recover  # never overwrites cache-restored state
    assert contents.index("name: Recover missing state") < contents.index("python main.py")
    assert "github.event_name == 'schedule'" in snapshot  # only stateful runs persist
    assert "--force origin bot-state-next:bot-state" in snapshot
    assert "git read-tree --empty" in snapshot  # snapshot holds only state files
    assert contents.rstrip().endswith('echo "State snapshot pushed to bot-state"')


def test_hosted_llm_skips_ollama_setup_and_passes_keys_from_secrets():
    contents = WORKFLOW.read_text(encoding="utf-8")
    assert "HOSTED_LLM: ${{ secrets.GEMINI_API_KEY != '' || secrets.GROQ_API_KEY != '' }}" in contents
    for step in ("name: Install Ollama", "name: Start Ollama", "name: Ensure intelligence model is available"):
        assert "env.HOSTED_LLM != 'true'" in _step_block(contents, step)
    run = _step_block(contents, "run: python main.py")
    assert "GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}" in run
    assert "GROQ_API_KEY: ${{ secrets.GROQ_API_KEY }}" in run


def test_watchdog_runs_on_live_runs_before_snapshot_with_least_privilege():
    contents = WORKFLOW.read_text(encoding="utf-8")
    watchdog = _step_block(contents, "name: Run timing watchdog")
    assert "python scripts/run_watchdog.py" in watchdog
    assert "github.event_name == 'schedule'" in watchdog
    assert contents.index("name: Run timing watchdog") < contents.index("name: Snapshot state to bot-state branch")
    assert "actions: read" in contents
    assert contents.index("name: Mark run start") < contents.index("python main.py")
