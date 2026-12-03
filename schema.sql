CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS users (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 80),
  timezone text NOT NULL,
  telegram_chat_id bigint,
  created_at timestamptz NOT NULL DEFAULT now(),
  deleted_at timestamptz
);

CREATE TABLE IF NOT EXISTS reminders (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  user_id uuid NOT NULL REFERENCES users(id),
  category text NOT NULL CHECK (category IN ('cook','cleaner','driver','dog_walker','rent','electricity','other')),
  payee_name text NOT NULL CHECK (char_length(payee_name) BETWEEN 1 AND 80),
  amount numeric(12,2) NOT NULL CHECK (amount > 0),
  currency char(3) NOT NULL DEFAULT 'INR',
  due_day smallint NOT NULL CHECK (due_day BETWEEN 1 AND 31),
  remind_days_before smallint NOT NULL DEFAULT 1 CHECK (remind_days_before BETWEEN 0 AND 7),
  remind_time time NOT NULL DEFAULT '09:00',
  next_fire_at timestamptz NOT NULL,
  next_cycle date NOT NULL,
  active boolean NOT NULL DEFAULT true,
  version int NOT NULL DEFAULT 1,
  idempotency_key text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  deleted_at timestamptz
);

-- The one index that matters: the scheduler only ever reads due rows.
CREATE INDEX IF NOT EXISTS reminders_due_idx ON reminders (next_fire_at) WHERE active AND deleted_at IS NULL;
CREATE INDEX IF NOT EXISTS reminders_user_idx ON reminders (user_id, created_at, id) WHERE deleted_at IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS reminders_idem_idx ON reminders (user_id, idempotency_key) WHERE idempotency_key IS NOT NULL;

CREATE TABLE IF NOT EXISTS notifications (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  reminder_id uuid NOT NULL REFERENCES reminders(id),
  cycle date NOT NULL,
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','sent','failed','skipped')),
  attempts int NOT NULL DEFAULT 0,
  last_error text,
  created_at timestamptz NOT NULL DEFAULT now(),
  sent_at timestamptz,
  UNIQUE (reminder_id, cycle)
);
CREATE INDEX IF NOT EXISTS notifications_pending_idx ON notifications (created_at) WHERE status = 'pending';

CREATE TABLE IF NOT EXISTS payments (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  reminder_id uuid NOT NULL REFERENCES reminders(id),
  cycle date NOT NULL,
  amount numeric(12,2),
  paid_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (reminder_id, cycle)
)
