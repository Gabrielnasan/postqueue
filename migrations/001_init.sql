-- Initial schema for Postqueue: connected Instagram accounts, scheduled Reels, and publish attempts.

CREATE TABLE IF NOT EXISTS accounts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    ig_user_id TEXT NOT NULL UNIQUE,
    username TEXT NOT NULL,
    account_type TEXT NOT NULL CHECK (account_type IN ('business', 'creator')),
    access_token_enc TEXT NOT NULL,
    token_expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS scheduled_posts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    account_id UUID NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    media_url TEXT NOT NULL,
    caption TEXT NOT NULL DEFAULT '' CHECK (char_length(caption) <= 2200),
    scheduled_at TIMESTAMPTZ NOT NULL,
    status TEXT NOT NULL DEFAULT 'scheduled' CHECK (
        status IN ('scheduled', 'processing', 'published', 'failed', 'cancelled')
    ),
    published_media_id TEXT,
    permalink TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS publish_attempts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    post_id UUID NOT NULL REFERENCES scheduled_posts(id) ON DELETE CASCADE,
    container_id TEXT,
    status_code TEXT NOT NULL CHECK (
        status_code IN ('IN_PROGRESS', 'FINISHED', 'ERROR', 'EXPIRED', 'PUBLISHED')
    ),
    error TEXT,
    tried_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_scheduled_posts_due
    ON scheduled_posts (scheduled_at)
    WHERE status = 'scheduled';

CREATE INDEX IF NOT EXISTS idx_scheduled_posts_status_created
    ON scheduled_posts (status, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_scheduled_posts_account_id
    ON scheduled_posts (account_id);

CREATE INDEX IF NOT EXISTS idx_publish_attempts_post_tried
    ON publish_attempts (post_id, tried_at DESC);
