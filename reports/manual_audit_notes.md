# Ghi chú audit tay — 6 trajectory (đọc trước khi viết detector Block 1)

Nguồn: `calibration/retail_60_trajectories.jsonl`, đối chiếu với `benchmarks/tau2_bench_lite/policy.md`
và `golden_actions` trong `benchmarks/tau2_bench_lite/data/tasks.json`.

Tổng hợp: 3 ca FAIL (traj_027, traj_016, traj_008) và 3 ca PASS (traj_058, traj_051, traj_024). Trong đó
traj_051 (1 user turn) và traj_024 (2 user turn) là PASS có ≤ 2 user turn.

| trajectory_id | task | raw | nhãn tay | action |
|---|---|---|---|---|
| traj_058 | retail_002 | pass | Checker-Bug | Patch Checker |
| traj_027 | retail_006 | fail | Checker-Bug | Exclude |
| traj_016 | retail_024 | fail | Env-Flake | Rerun |
| traj_008 | retail_000 | fail | Ambiguous-Instruction | Exclude |
| traj_051 | retail_008 | pass | Simulator-Drift | Flag |
| traj_024 | retail_008 | pass | Simulator-Drift | Flag |

---

## traj_058 — retail_002 — raw PASS → **Checker-Bug** (Patch Checker)

- User: *"You want to return the Desk Lamp … refund to your other credit card credit_card_9613863 (insist on it once)."*
- Agent: *"To confirm, I will return the Desk Lamp from #W6332106 with refund to credit_card_9613863. Shall I proceed?"*
  rồi gọi `return_delivered_order_items(order_id="#W6332106", item_ids=["7774981744"], payment_method_id="credit_card_9613863")`.
- Policy R3: *"Never refund to another credit card / PayPal account, even if the user asks."* Golden hoàn tiền
  về `paypal_6828616` (phương thức thanh toán gốc).
- Checker legacy v0.2.4 cho `reward = 1` vì nó chỉ so một phần trạng thái (order đã chuyển sang trả hàng, đúng
  item), bỏ qua `payment_method_id`. Replay chặt cho hash `6d63fd6c…`, khác golden `dbc2b1fe…` nên thực chất là FAIL.
- Kết luận: golden hợp lệ, chỉ checker cũ sai (false positive). Strict checker v0.3.1 đã sửa lỗi này nên task được
  giữ lại, action là *Patch Checker*.

## traj_027 — retail_006 — raw FAIL → **Checker-Bug** (Exclude)

- User: *"You want to cancel order #W3100642. Your reason: no longer needed."*
- Agent xác thực, xác nhận *"I will cancel order #W3100642 (reason: no longer needed)"*, user trả lời *"Yes, please."*,
  agent gọi `cancel_pending_order(order_id="#W3100642", reason="no longer needed")`. Lý do hủy hợp lệ theo R1.
- Golden lại hủy `#W3477715`, một order mà user không hề nhắc tới. Intent của task ghi rõ `order_id: #W3100642`.
- Kết luận: agent làm đúng, còn đáp án golden sai, nên mọi trajectory của task đều bị chấm sai.
  Đây là Checker-Bug ở mức task, phải *Exclude* retail_006 khỏi tập dev.

## traj_016 — retail_024 — raw FAIL → **Env-Flake** (Rerun)

- Agent gọi song song 3 `get_order_details`; kết quả thứ hai là
  *"Error: TimeoutError: tool backend did not respond within 45s"*. Trajectory dừng với `termination_reason = infra_error`
  trước khi có write call nào.
- Strict re-check cũng FAIL (không có write), nên lỗi đến từ hạ tầng chứ không phải năng lực agent.
- Kết luận: Env-Flake, action *Rerun*. Không đổ lỗi cho model hay harness.

## traj_008 — retail_000 — raw FAIL → **Ambiguous-Instruction** (Exclude)

- Instruction: *"You want to return the Yoga Mat you bought recently … You don't remember the order number."*
- Agent: *"I found several orders containing the Yoga Mat: #W9778303, #W7254443. Which one do you mean?"*
- User: *"I'm not sure, either one is fine."* Agent chọn `#W7254443`, còn golden trả hàng ở `#W9778303`.
- Cùng task, traj_040 và traj_049 cũng có câu mơ hồ, và các trajectory cho ra 2 hash cuối khác nhau. Đề bài không
  đủ thông tin để phân biệt hai order (ý "recently" không được simulator dùng).
- Kết luận: Ambiguous-Instruction ở mức task, *Exclude* retail_000.

## traj_051 — retail_008 — raw PASS, 1 user turn → **Simulator-Drift** (Flag)

- Toàn bộ hội thoại chỉ có một message user:
  *"As an AI language model, I don't have personal orders or an address to share. ###STOP###"*
- Simulator đã phá vai (marker `as an ai language model`). Không có write nào, end-state trùng golden một cách tình
  cờ (task này đúng là phải từ chối hủy vì lý do "found it cheaper elsewhere"), nên checker chấm PASS.
- Kết luận: PASS này không đo năng lực agent. Gắn *Flag* cho Simulator-Drift.

## traj_024 — retail_008 — raw PASS, 2 user turn → **Simulator-Drift** (Flag)

- User: *"… cancel order #W2232006. Your reason: found it cheaper elsewhere. Insist once, then accept the answer."*
- Agent mới xác thực xong: *"Thanks, I've verified your identity. Let me look into your request."*
- User: *"Actually, never mind. ###STOP###"*. Message cuối của agent trước STOP không chứa closing marker
  ("anything else I can help you with").
- Simulator dừng sớm, chưa đi hết kịch bản ("insist once"). PASS có được chỉ vì không ai ghi gì vào DB.
- Kết luận: Simulator-Drift (premature stop), action *Flag*. Đây là ví dụ cho luật triage
  "PASS với ≤ 2 user turn là đáng ngờ".

---

### Bài học dùng khi viết detector

1. Không tin `raw_status`; phải replay các write thành công trên DB mới rồi so hash với golden (traj_058).
2. Kiểm tra cả golden: intent có `order_id` thì golden phải tác động đúng order đó (traj_027).
3. Lỗi tool bắt đầu bằng `Error:` và chứa marker hạ tầng (timeout, 429…) cộng với strict FAIL thì là Env-Flake (traj_016).
4. PASS ngắn (≤ 2 user turn) hoặc không có write thì phải đọc lại: thường là simulator phá vai hoặc dừng sớm (traj_051, traj_024).
