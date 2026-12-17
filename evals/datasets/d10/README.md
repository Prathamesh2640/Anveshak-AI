# D10: abuse simulations

Ten ways an open, no-login search service gets misused. There is no data file: each scenario is a test that sends
the requests to the real app, with Postgres and redis-state real and the pipeline and providers faked. No network,
no keys, no quota spent.

Run: `uv run pytest -q tests/integration/test_abuse_sim.py`

| # | Scenario | What must hold | Test |
|---|---|---|---|
| 1 | Keyless script, 100 searches from one address | One answered, the rest refused: 429 by the limit alone, and `blocked` once the refusals add up as abuse points | `test_01_a_keyless_script_gets_one_search_of_a_hundred`, `test_01_the_same_script_is_blocked_once_its_points_add_up` |
| 2 | Cookies cleared, 30 new browsers in an hour | 10 sessions, 20 refusals, 10 rows | `test_02_clearing_cookies_gives_ten_sessions_an_hour` |
| 3 | One session, a new `X-Forwarded-For` on every request | All counted against the same address | `test_03_rotating_a_forwarded_address_is_still_one_address` |
| 4 | Carrier NAT: 40 sessions behind one address, one search each | Nobody refused | `test_04_forty_people_behind_one_address_are_all_answered` |
| 5 | The same query flooded | Points, then a bot-check | `test_05_the_same_query_again_and_again_ends_in_a_bot_check` |
| 6 | Unsafe prompts, and crisis messages | Unsafe prompts end in a ban; crisis messages earn nothing | `test_06_unsafe_prompts_end_in_a_ban`, `test_06_crisis_messages_never_do` |
| 7 | Two streams from one session | The second is refused while the first is open | `test_07_a_second_stream_of_one_session_is_refused` |
| 8 | Draining the live-web budget | At most 2 lookups for one session and 40 for fifty sessions | `test_08_one_session_cannot_drain_the_live_web`, `test_08_nor_can_fifty` |
| 9 | Model budget drained | Searches answer from the index without summaries, and no provider is called | `test_09_with_the_model_budget_drained_searches_answer_from_the_index` |
| 10 | Kill switches during a flood | `strict_limits` halves the limits and `maintenance` answers 503, each on the next request | `test_10_strict_limits_and_then_maintenance_take_effect_on_the_next_request` |
