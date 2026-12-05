-- 공고 상태 변경 기록 (누가·언제·어떤 공고를·무엇에서 무엇으로)
-- 실행(Docker DB): docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < migration_006_status_log.sql
--
-- 기록하는 곳 (둘 다 상태 UPDATE와 같은 트랜잭션에서 INSERT → 변경과 기록이 함께 커밋/롤백)
--   agent     : agent/tools.py update_posting_status (사용자 확인 후 실행된 경우만). thread_id = 대화 id
--   dashboard : job_dashboard PATCH /api/postings/[id]. thread_id = NULL
-- 실제로 값이 바뀐 경우만 기록한다 (같은 상태로 다시 저장하면 기록 안 함).

CREATE TABLE IF NOT EXISTS posting_status_log (
    id          BIGSERIAL PRIMARY KEY,
    posting_id  INTEGER NOT NULL REFERENCES job_postings(id),
    old_status  TEXT NOT NULL,
    new_status  TEXT NOT NULL,
    changed_via TEXT NOT NULL CHECK (changed_via IN ('agent', 'dashboard')),  -- 변경 경로
    thread_id   TEXT,                                                         -- agent 대화 id (dashboard는 NULL)
    changed_at  TIMESTAMP NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_status_log_posting ON posting_status_log (posting_id, changed_at);
