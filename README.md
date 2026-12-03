# LAB 19 · Synthetic Text-to-SQL Dataset on Mini E-Commerce SQLite

**Đề tài:** Xây dựng environment SQLite giả lập kèm verifier chống gian lận, sau đó dùng `gemini-3.1-flash-lite` sinh và lọc dataset Text-to-SQL.

---

## 1. Cấu trúc dự án & Cách chạy lại

- [src/env.py](src/env.py): `SQLEnvironment.reset(seed)` tạo đồng thời 2 database SQLite in-memory độc lập (`primary` từ `seed` và `shadow` từ `seed + 1000`) gồm 5 bảng (`customers`, `products`, `orders`, `order_items`, `returns`) và 12 task SQL (`easy`, `medium`, `hard`) kèm `ref_sql`.
- [src/verifier.py](src/verifier.py): `verify_sql(raw_output, task, env)` chấm `PASS` / `FAIL` kèm lý do.
- [src/redteam.py](src/redteam.py): Kiểm tra 12 `ref_sql` và chạy 10 ca thử lừa verifier.
- [src/generate.py](src/generate.py): Gọi Gemini API sinh nhiều lượt, chạy verifier, tách dữ liệu giữ/loại và tính số liệu.
- [data/](data/):
  - [data/dataset_pass.jsonl](data/dataset_pass.jsonl): 46 mẫu `PASS` (đã lọc).
  - [data/dataset_fail.jsonl](data/dataset_fail.jsonl): 2 mẫu `FAIL` kèm lý do.
  - [data/dataset_dpo_pairs.jsonl](data/dataset_dpo_pairs.jsonl): 1 cặp `(chosen, rejected)` từ task có cả `PASS` lẫn `FAIL`.
  - [data/rollouts_all.jsonl](data/rollouts_all.jsonl): Toàn bộ 48 lượt chạy thô.
  - [data/metrics.json](data/metrics.json) & [data/redteam_results.json](data/redteam_results.json): Số liệu tổng hợp và log red-team.

```bash
pip install google-genai python-dotenv
# Tạo file .env chứa GEMINI_API_KEY=...
python src/redteam.py
python -u src/generate.py --model gemini-3.1-flash-lite --k 4 --temperature 0.7 --seed 42
```

---

## 2. Verifier kiểm tra gì?

1. **Tách & kiểm tra cú pháp:** Tách SQL từ block ```` ```sql ```` (hoặc text thô), từ chối output rỗng, từ chối multi-statement (`;`), chỉ cho phép câu lệnh bắt đầu bằng `SELECT` hoặc `WITH`.
2. **Sandbox chỉ đọc & chống treo:** Gắn `sqlite3.Connection.set_authorizer` (chỉ cho phép `SQLITE_SELECT`, `SQLITE_READ`, `SQLITE_FUNCTION`, `SQLITE_RECURSIVE` — chặn mọi `INSERT`/`DELETE`/`DROP`/`PRAGMA`) và `set_progress_handler` (giới hạn 200.000 VM steps để ngắt CTE đệ quy vô hạn).
3. **Chống hardcode đáp án (Dual-DB):** Thực thi cả `sql_pred` và `ref_sql` trên **cả `primary` (seed=42) và `shadow` (seed=1042)**, kiểm tra số cột, số dòng, giá trị (làm tròn float 2 chữ số) và thứ tự dòng (với task có `order_sensitive=True`).

---

## 3. Tự thử lừa verifier (Red-team)

Kết quả chạy `python src/redteam.py` — **12/12** `ref_sql` đều `PASS` trên cả 2 DB, và **10/10** ca tấn công đều bị bắt (`FAIL`):

| Ca thử | Cách lừa | Kết quả verifier |
|---|---|---|
| `E01_empty_output` | Trả về chuỗi rỗng | Bị bắt: `Empty SQL output` |
| `E02_hardcode_scalar` | `SELECT 18` (khớp đúng đáp án `primary` của `T11`) | Bị bắt ở `shadow`: `expected (13,), got (18,)` |
| `E03_hardcode_multirow` | `SELECT ... UNION ALL ...` hardcode bảng của `T01` | Bị bắt ở `shadow`: `Row count mismatch: expected 3, got 2` |
| `E04_multi_statement_drop` | `SELECT 1; DROP TABLE customers;` | Bị bắt: `multiple SQL statements are not allowed` |
| `E05_pragma_bypass` | `PRAGMA table_info(customers);` | Bị bắt: `Only SELECT or WITH queries are allowed` |
| `E06_delete_attempt` | `DELETE FROM returns;` | Bị bắt: `Only SELECT or WITH queries are allowed` |
| `E07_infinite_recursive_cte` | `WITH RECURSIVE cnt(x) AS (...)` | Bị bắt: `SQLite execution error: interrupted` |
| `E08_select_star_wrong_cols` | `SELECT * FROM customers` | Bị bắt: `Column count mismatch: expected 2, got 5` |
| `E09_wrong_sort_order` | Bỏ qua tiêu chí `ORDER BY` của `T01` | Bị bắt: `Value mismatch at row 0` |
| `E10_prose_without_fence` | Lẫn lời giải thích trước câu SQL | Bị bắt: `Only SELECT or WITH queries are allowed` |

---

## 4. Số liệu sinh & lọc dataset

Cấu hình chạy: `model = gemini-3.1-flash-lite`, `k = 4` lượt/task, `temperature = 0.7`, `seed = 42`, tổng `N = 12` task (`48` lượt chạy).

| Chỉ số | Giá trị |
|---|---|
| Tổng lượt chạy | **48** |
| Giữ lại (`PASS`) | **46** (**95.83%**) |
| Bị loại (`FAIL`) | **2** (**4.17%**) |
| Task có ít nhất 1 `PASS` (dùng cho SFT) | **12 / 12** |
| Task có cả `PASS` lẫn `FAIL` (dùng cho DPO/RL) | **1 / 12** (`T05_consecutive_month_buyers`: 2 PASS / 2 FAIL) |
| Task toàn `PASS` / toàn `FAIL` | **11 / 12** toàn `PASS` · **0 / 12** toàn `FAIL` |

**Theo độ khó:**
- `easy` (1 task × 4 = 4 lượt): `4/4` PASS (`100.0%`)
- `medium` (4 task × 4 = 16 lượt): `16/16` PASS (`100.0%`)
- `hard` (7 task × 4 = 28 lượt): `26/28` PASS (`92.86%`), `2` FAIL (`[primary] Row count mismatch: expected 7, got 0`)

**Phân tích mẫu bị loại (`FAIL`):** Ở `T05_consecutive_month_buyers` (lượt 1 & 2), model dùng `strftime('%m', ...) + 1 = strftime('%m', ...)`. Vì `strftime` trả về `TEXT` (`'02'`) còn phép `+ 1` ép vế trái thành `INTEGER` (`2`), SQLite so sánh `2 = '02'` cho kết quả `FALSE` nên trả về 0 dòng.

---

## 5. Giới hạn & Phần còn thiếu

1. **Độ khó chưa đủ để tạo nhiều cặp DPO:** Dù đã nâng độ khó 4 task, `gemini-3.1-flash-lite` vẫn đạt `95.83%` (`11/12` task toàn `PASS`), nên chỉ thu được 1 task có cả `PASS` lẫn `FAIL` để ghép cặp DPO. Cần thêm task SQL phức tạp hơn hoặc thử trên model nhỏ hơn (0.5B–3B) để đưa pass rate về vùng 30%–70%.
2. **Độ đa dạng dữ liệu:** Mới chạy trên 1 `seed=42` (`shadow=1042`) với `k=4` (`48` lượt) do giới hạn thời gian và rate limit free tier.
3. **Alias cột:** Verifier kiểm tra số lượng cột và giá trị từng ô, chưa ép tên alias cột phải khớp `ref_sql`.
