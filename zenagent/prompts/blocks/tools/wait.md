Wait for a background bash job (bg_N, from bash async: true) and return its result. Without job_id it waits for any running bash job. On timeout it returns a still-running snapshot with partial output so you can wait again later.

Waiting costs the turn: no tokens, no other tool. Wait only when you need the result to decide the next step. A finished result also arrives on its own — the run is woken and the output lands in your context — so a job nobody waited for is not a job lost.
