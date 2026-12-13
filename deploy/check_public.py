"""Verify public HTTP and a real Streamlit WebSocket session (run locally)."""
import json
import os
import time
import urllib.request

import websocket
from streamlit.proto.BackMsg_pb2 import BackMsg
from streamlit.proto.ForwardMsg_pb2 import ForwardMsg

os.environ["NO_PROXY"] = "123.57.40.246"
base = "http://123.57.40.246"
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
with opener.open(base + "/_stcore/health", timeout=15) as response:
    assert response.read() == b"ok"
with opener.open(base, timeout=15) as response:
    assert response.status == 200

ws = websocket.create_connection(
    "ws://123.57.40.246/_stcore/stream",
    origin=base,
    subprotocols=["streamlit"],
    timeout=20,
)
request = BackMsg()
request.rerun_script.query_string = ""
ws.send_binary(request.SerializeToString())
messages = []
button_id = None
offline_id = None
deadline = time.monotonic() + 30
finished = False
while time.monotonic() < deadline:
    raw = ws.recv()
    if not raw:
        break
    message = ForwardMsg()
    message.ParseFromString(raw)
    messages.append(str(message))
    if message.HasField("delta") and message.delta.HasField("new_element"):
        element = message.delta.new_element
        if element.HasField("button") and element.button.label == "离线基础演示":
            button_id = element.button.id
        if element.HasField("checkbox") and element.checkbox.label == "离线菜品规划（不调用模型）":
            offline_id = element.checkbox.id
    if message.HasField("script_finished") and message.script_finished != ForwardMsg.FINISHED_EARLY_FOR_RERUN:
        finished = True
        break
content = "\n".join(messages)
assert finished, "Streamlit script did not complete"
assert "人间食事" in content, "Project title missing"
assert "按当前参数生成菜单" in content, "Planning button missing"
assert "type: EXCEPTION" not in content, "App raised an exception"
assert button_id, "Planning button ID missing"
plan_request = BackMsg()
widget = plan_request.rerun_script.widget_states.widgets.add()
widget.id = button_id
widget.trigger_value = True
if offline_id:
    offline_widget = plan_request.rerun_script.widget_states.widgets.add()
    offline_widget.id = offline_id
    offline_widget.bool_value = True
ws.send_binary(plan_request.SerializeToString())
plan_messages = []
plan_finished = False
deadline = time.monotonic() + 30
while time.monotonic() < deadline:
    raw = ws.recv()
    if not raw:
        break
    message = ForwardMsg()
    message.ParseFromString(raw)
    plan_messages.append(str(message))
    if message.HasField("script_finished") and message.script_finished != ForwardMsg.FINISHED_EARLY_FOR_RERUN:
        plan_finished = True
        break
ws.close()
plan_content = "\n".join(plan_messages)
assert plan_finished, "Plan did not complete"
assert "采购清单" in plan_content and "当前方案" in plan_content, "Plan results missing"
assert "type: EXCEPTION" not in plan_content, "Planning raised an exception"
print(json.dumps({"http": 200, "health": "ok", "websocket": "connected",
                  "app_render": "passed", "plan_generation": "passed",
                  "messages": len(messages) + len(plan_messages)}, ensure_ascii=False))
