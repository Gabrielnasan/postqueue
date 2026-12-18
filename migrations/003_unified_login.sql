-- Support Meta Unified Login (graph.facebook.com + Config ID + Business Portfolio)
-- alongside legacy Instagram Login (graph.instagram.com).

ALTER TABLE accounts
    ADD COLUMN IF NOT EXISTS auth_mode TEXT NOT NULL DEFAULT 'instagram_login'
        CHECK (auth_mode IN ('unified_login', 'instagram_login')),
    ADD COLUMN IF NOT EXISTS client_business_id TEXT;
