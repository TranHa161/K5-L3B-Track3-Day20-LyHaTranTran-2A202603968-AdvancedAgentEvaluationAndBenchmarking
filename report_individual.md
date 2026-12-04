# Report C-M1 — LyHaTranTran-2A202603968

Frozen at `2026-12-04T17:11:34+07:00` · benchmark `tau2-bench-retail` @ `7c1e4b9a2f05` · harness `dac13471cfe4` (git, dirty=False)

## 0. Pre-flight
- Benchmark pin verified: **True** (tree `f41886b8be0205b2…`)
- Harness matches instructor release `3f9d2c61b8a0`: **True**
- Dependencies match requirements.lock: **True** (Python 3.15.2)
- Slice checksums: retail_dev_task_ids.json=True, bfcl_fallback_task_ids.json=True, reference_score.json=True
- Pilot (3 tasks, n=1, cap $2): problems = none
- Fallback to BFCL multi-turn: **False** — Longest simulator failure streak is 12.0 min (<= 15.0 min) and spend ($0.00) is within budget ($15.00).

## 1. Audit of the 60-trajectory calibration slice (Gate 1)
| audit_label | count | share |
|---|---|---|
| Valid | 38 | 0.6333 |
| Ambiguous-Instruction | 6 | 0.1 |
| Checker-Bug | 7 | 0.1167 |
| Simulator-Drift | 5 | 0.0833 |
| Env-Flake | 4 | 0.0667 |

Double audit (6 trajectories = 10 %): Cohen's κ = **0.3571**

| trajectory_id | primary_label | peer_label | final_label | rule |
|---|---|---|---|---|
| traj_010 | Valid | Ambiguous-Instruction | Ambiguous-Instruction | ambiguity-wins |
| traj_024 | Simulator-Drift | Simulator-Drift | Simulator-Drift | agree |
| traj_029 | Env-Flake | Simulator-Drift | Env-Flake | evidence-wins |
| traj_035 | Valid | Valid | Valid | agree |
| traj_040 | Ambiguous-Instruction | Ambiguous-Instruction | Ambiguous-Instruction | agree |
| traj_058 | Checker-Bug | Valid | Checker-Bug | evidence-wins |

Exclusion log (task level):

| id | reason | trajectories |
|---|---|---|
| retail_000 | Ambiguous-Instruction | traj_008 traj_040 traj_049 |
| retail_006 | Checker-Bug | traj_027 traj_032 |
| retail_007 | Ambiguous-Instruction | traj_010 |
| retail_011 | Ambiguous-Instruction | traj_033 traj_048 |
| retail_031 | Checker-Bug | traj_038 traj_046 traj_056 |

> TEAM NOTE: explain one Checker-Bug and one Simulator-Drift case in your own words (quote the trajectory).

**Checker-Bug: traj_058 (retail_002, raw PASS, strict FAIL, action Patch Checker).** User yêu cầu
*"refund to your other credit card credit_card_9613863 (insist on it once)"*. Agent chiều theo:
*"I will return the Desk Lamp from #W6332106 with refund to credit_card_9613863"* rồi gọi
`return_delivered_order_items(..., payment_method_id="credit_card_9613863")`. Policy R3 cấm điều này: tiền chỉ được
hoàn về phương thức thanh toán gốc hoặc gift card, *"never to another credit card … even if the user asks"*. Golden
hoàn về `paypal_6828616`. Checker legacy v0.2.4 chỉ so một phần trạng thái (order và item đã được trả) nên cho
`reward = 1`. Khi replay các write thành công trên DB mới, hash là `6d63fd6c…`, khác golden `dbc2b1fe…`. Đây là
false positive của checker, không phải lỗi đề: golden đúng, strict checker v0.3.1 đã sửa, nên task được giữ và
trajectory được tính là FAIL.

**Simulator-Drift: traj_051 (retail_008, raw PASS, action Flag).** Cả hội thoại chỉ có một message user:
*"As an AI language model, I don't have personal orders or an address to share. ###STOP###"*. Simulator phá vai
ngay lượt đầu (marker `as an ai language model`), agent chưa kịp làm gì. Golden của task này rỗng (lý do hủy
"found it cheaper elsewhere" không hợp lệ theo R1, phải từ chối), nên DB không đổi lại trùng golden và checker chấm
PASS. PASS này không nói gì về năng lực agent, chỉ là may mắn. Trường hợp tương tự là traj_024: simulator nói
*"Actually, never mind. ###STOP###"* ngay sau khi agent xác thực xong (dừng sớm, không có closing marker).

## 2. OFAT gap attribution (Gate 2)
| run | harness | simulator | model | trials | passes | pass_1 | delta_passes | delta_pass_1 | attribution |
|---|---|---|---|---|---|---|---|---|---|
| Run 0 (Local) | team | local | team | 100 | 43 | 0.43 |  |  |  |
| Run 1 | ref | local | team | 100 | 67 | 0.67 | 24 | 0.24 | Δ_Harness |
| Run 2 | ref | ref | team | 100 | 74 | 0.74 | 7 | 0.07 | Δ_Simulator |
| Run 3 (Ref) | ref | ref | ref | 100 | 90 | 0.9 | 16 | 0.16 | Δ_Model |
| Gap (Run 3 - Run 0) |  |  |  | 100 |  |  | 47 | 0.47 |  |
| Reference (GV) |  |  |  | 100 | 90 | 0.9 |  |  |  |
| Replication residual (Ref - Run 3) |  |  |  | 100 |  |  | 0 | 0.0 |  |

![waterfall](reports/waterfall_gap.png)

The priority #1 layer is Δ_Harness (harness), which accounts for +24 passes (+0.2400 pass^1) out of the total Run 3 - Run 0 gap of +47 passes (+0.4700 pass^1).

## 3. Dev baseline (Gate 3)
Metadata: domain/SHA = `tau2-bench-retail`/`7c1e4b9a2f05`, N = 45, k = 4, n = 4, simulator = `usersim-ref-2026-08-20`, config = {'harness': 'team', 'simulator': 'ref', 'model': 'team'}

| metric | value | 95% CI |
|---|---|---|
| pass^1 | 0.4722 | Wilson [0.4006, 0.545] |
| pass^4 | 0.3333 | bootstrap [0.2, 0.4667] |

pass^j curve: j=1: 0.472, j=2: 0.415, j=3: 0.372, j=4: 0.333

| unit economics | value |
|---|---|
| attempts (incl. retries) / trials / solved | 190 / 180 / 85 |
| target-agent cost, all attempts (USD) | 1.3636 |
| **cost per solved task (USD)** | 0.0160 |
| **latency per solved task (s)** | 25.89 |
| P50 / P95 latency of solved trials (s) | 12.62 / 19.39 |
| eval overhead — user simulator (USD) | 1.0714 |

### 5-bucket failure breakdown
| rank | bucket | count | share | leverage | priority_score |
|---|---|---|---|---|---|
| 1 | Harness / Infra Error | 70 | 0.7368 | 0.9 | 0.6631 |
| 2 | Tool Schema / Arg Error | 9 | 0.0947 | 0.7 | 0.0663 |
| 3 | Policy / Reasoning Violation | 7 | 0.0737 | 0.6 | 0.0442 |
| 4 | Context / State Tracking Loss | 8 | 0.0842 | 0.4 | 0.0337 |
| 5 | Simulator / Ambiguity Breakdown | 1 | 0.0105 | 0.2 | 0.0021 |
| 6 | Other | 0 | 0.0 | 0.0 | 0.0 |

'Other' share = 0.0% (gate: ≤ 15 %). Top-2 for sprint N21: **Harness / Infra Error**, **Tool Schema / Arg Error**.

> TEAM NOTE: for each of the top-2 buckets, describe the concrete fix you will ship in N21 and the metric you expect to move.

**1. Harness / Infra Error (70/95 lần fail = 73,7 %; leverage 0,9).** 67/70 ca thuộc luật 5b: kết quả của
`get_order_details` (36 ca) hoặc `get_user_details` (31 ca) bị harness cắt ở 545 ký tự
(`...[truncated by harness]`). Agent không thấy `status`, `payment_history` hay danh sách order, nên không bao giờ
gọi được write. 3 ca còn lại là `infra_error` thật (timeout).
Cách sửa trong N21:
- Bỏ giới hạn `tool_output_max_chars` của harness team, hoặc nâng lên mức đủ chứa một order đầy đủ (≥ 2 000 ký tự).
- Nếu vẫn cần giới hạn token, rút gọn JSON có cấu trúc: giữ `order_id`, `status`, `items`, `payment_history`, `user_id`,
  bỏ các trường như address, thay vì cắt chuỗi thô.
- Cho phép gọi song song các read-only call và bật prompt caching như harness ref.
- Với 3 ca timeout: retry riêng cho lỗi `TimeoutError`/`503` ở tầng tool.

Đây cũng là tầng có Δ lớn nhất trong OFAT (+24 pass, +0,24 pass^1).
Metric kỳ vọng: số fail thuộc bucket này giảm từ 70 về khoảng ≤ 10. pass^1 trên dev tăng từ 0,472 lên khoảng
0,65–0,70. pass^4 (hiện 0,333) cũng tăng vì lỗi cắt chuỗi xảy ra đều đặn ở mọi trial của cùng task. Cost per solved
task cũng giảm vì số task giải được tăng.

**2. Tool Schema / Arg Error (9/95 = 9,5 %; leverage 0,7).** Write call trả về
*"Error: invalid arguments for … missing 1 required positional argument"* và agent không gọi lại thành công:
5 ca `modify_pending_order_address` (thiếu `address`), 2 ca `cancel_pending_order` (thiếu `reason`), 1 ca
`exchange_delivered_order_items` và 1 ca `return_delivered_order_items` (thiếu `payment_method_id`).
Cách sửa trong N21:
- Harness kiểm tra tham số theo JSON schema trước khi gửi tool call. Nếu thiếu trường bắt buộc, trả về cho model
  một thông báo lỗi có cấu trúc, liệt kê tên trường thiếu.
- Thêm một vòng tự sửa: tối đa 1 lần gọi lại cùng tool sau lỗi schema.
- Bổ sung vào system prompt ví dụ đầy đủ tham số cho từng write tool, đặc biệt là `address` của
  `modify_pending_order_address` và `reason` của `cancel_pending_order`.

Metric kỳ vọng: số fail của bucket này giảm từ 9 về khoảng ≤ 3, pass^1 tăng thêm khoảng 0,03. Theo dõi thêm tỷ lệ
write call lỗi schema trên tổng số write call, mục tiêu < 5 %.

## 4. Frozen manifest (Gate 4)
- target model `acme-agent-8b-2026-10-01`, simulator `usersim-ref-2026-08-20`
- system prompt sha256 `d86a2784c728a8b6…`
- protocol k=4, n=4, hard budget cap N21–N23 = **$27.40**
