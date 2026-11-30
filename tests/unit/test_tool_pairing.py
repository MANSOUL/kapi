"""工具调用配对（unit）：_ensure_tool_results（langchain 消息版）。

2026-11-30 郴州 PPT 线上故障：轮数到上限进 final_llm 时，最后
一条 AIMessage 带 tool_calls、后面没有 ToolMessage，DeepSeek
直接 400，而且这条没结果的调用会被 checkpointer 存下来，之后
每一轮都 400，会话卡死。infra/graph.py 的 call_llm / final_llm
在调模型前都用这个函数修历史。
"""
import unittest

from infra.graph import _ensure_tool_results
from langchain_core.messages import (
    AIMessage, HumanMessage, ToolMessage,
)


def _ai_with_call(call_id, name="read"):
    return AIMessage(content="", tool_calls=[
        {"name": name, "args": {"path": "x.txt"}, "id": call_id,
         "type": "tool_call"}])


class TestEnsureToolResults(unittest.TestCase):
    def test_dangling_call_gets_synthetic_right_after_it(self):
        msgs = [HumanMessage(content="查"), _ai_with_call("c1")]
        fixed, synthetic = _ensure_tool_results(msgs, "未执行")
        self.assertEqual(len(synthetic), 1)
        self.assertIsInstance(synthetic[0], ToolMessage)
        self.assertEqual(synthetic[0].tool_call_id, "c1")
        self.assertEqual(synthetic[0].content, "未执行")
        self.assertEqual(fixed[-1], synthetic[0])
        self.assertEqual(fixed[-2], msgs[-1])

    def test_paired_calls_untouched(self):
        msgs = [HumanMessage(content="查"), _ai_with_call("c1"),
                ToolMessage(content="结果", tool_call_id="c1")]
        fixed, synthetic = _ensure_tool_results(msgs, "未执行")
        self.assertEqual(synthetic, [])
        self.assertEqual(fixed, msgs)

    def test_multiple_dangling_calls_each_get_one(self):
        msgs = [AIMessage(content="", tool_calls=[
            {"name": "a", "args": {}, "id": "c1", "type": "tool_call"},
            {"name": "b", "args": {}, "id": "c2", "type": "tool_call"}])]
        fixed, synthetic = _ensure_tool_results(msgs, "未执行")
        self.assertEqual([s.tool_call_id for s in synthetic],
                         ["c1", "c2"])
        self.assertEqual(len(fixed), 3)

    def test_dangling_in_the_middle_is_fixed_in_place(self):
        """中间断掉的调用也要修：合成结果插在调用后面，而不是末尾，
        保持 assistant(tool_calls) → tool 的顺序。"""
        msgs = [HumanMessage(content="查"), _ai_with_call("c1"),
                HumanMessage(content="继续")]
        fixed, synthetic = _ensure_tool_results(msgs, "未执行")
        self.assertEqual(len(synthetic), 1)
        self.assertEqual(fixed[2], synthetic[0])
        self.assertIsInstance(fixed[2], ToolMessage)

    def test_no_tool_calls_is_noop(self):
        msgs = [HumanMessage(content="hi"),
                AIMessage(content="你好")]
        fixed, synthetic = _ensure_tool_results(msgs, "未执行")
        self.assertEqual(synthetic, [])
        self.assertEqual(fixed, msgs)


if __name__ == "__main__":
    unittest.main()
