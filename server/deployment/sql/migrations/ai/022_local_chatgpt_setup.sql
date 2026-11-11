-- migrate:up
CREATE TABLE ai.local_chatgpt_setup (LIKE ai.local_claude_setup INCLUDING ALL);
-- migrate:down
-- Preserve setup history.
