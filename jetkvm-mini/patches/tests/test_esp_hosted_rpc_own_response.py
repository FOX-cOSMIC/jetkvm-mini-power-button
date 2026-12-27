#!/usr/bin/env python3
"""Static contract: every task that asks the C5 gets the answer to its own question."""

from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
PATCH = ROOT / "patches" / "esp_hosted-2.12.3-rpc-own-response.patch"

patch_text = PATCH.read_text(encoding="utf-8")
cmake_text = (ROOT / "CMakeLists.txt").read_text(encoding="utf-8")
added = "\n".join(line[1:] for line in patch_text.splitlines() if line.startswith("+"))

# There is no queue any more that all waiting tasks share.
assert "-static queue_handle_t rpc_rx_q = NULL;" in patch_text
assert "rpc_rx_q" not in added
# The answer is stored with its question before the waiting task is woken.
assert "sync_rsp_table[i].uid == app_resp->uid && !sync_rsp_table[i].resp" in added
assert added.index("sync_rsp_table[i].resp = app_resp;") < added.index("_h_post_semaphore(sync_rsp_table[i].sem)")
# A late answer is dropped, not kept for the next question.
assert "late response" in added
# A request that could not be sent wakes the task that sent it.
assert "app_resp->uid = app_req->uid;" in added
# Whoever waits frees the request, so nobody else touches it once an answer may come.
sent = added.index("Once it is sent, the response may")
assert added.index("RPC_FREE_BUFFS();", sent) < added.index("Clean up first: the task that waits frees app_req")
failed = added[added.index("Clean up first: the task that waits frees app_req"):]
assert "app_req" not in failed[failed.index("if (deliver_sync_resp(app_resp)) {"):failed.index("return FAILURE;")]
# Two tasks never get the same number: counting happens with the lock held.
count = patch_text.rindex(" \tuid++;", 0, patch_text.index(" \tapp_req->uid = uid;"))
assert "_h_lock_mutex(sync_rsp_mutex" in patch_text[:count].splitlines()[-1]
assert "apply_managed_component_patch(patches/esp_hosted-2.12.3-rpc-own-response.patch)" in cmake_text
