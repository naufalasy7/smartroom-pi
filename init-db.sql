-- Smart Room Comfort Mapping Database Schema
-- Auto-initialized on first PostgreSQL startup

-- Create ENUM types
CREATE TYPE IF NOT EXISTS kind AS ENUM ('reading', 'event', 'system');
CREATE TYPE IF NOT EXISTS mode AS ENUM ('auto', 'manual');

-- Table: devices
CREATE TABLE IF NOT EXISTS devices (
    device_id VARCHAR(32) PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    location VARCHAR(100),
    pairing_hash CHAR(64) NOT NULL,
    auth_token VARCHAR(32) NOT NULL,
    enabled BOOLEAN DEFAULT TRUE,
    firmware VARCHAR(50) DEFAULT 'esp32',
    last_seen TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    last_rssi INTEGER DEFAULT 0,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW()
);

-- Table: readings
CREATE TABLE IF NOT EXISTS readings (
    id SERIAL PRIMARY KEY,
    device_id VARCHAR(32) NOT NULL,
    ts TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    t FLOAT DEFAULT 0,
    h FLOAT DEFAULT 0,
    gas INTEGER DEFAULT 0,
    ldr INTEGER DEFAULT 0,
    snd INTEGER DEFAULT 0,
    m1 INTEGER DEFAULT 0,
    m2 INTEGER DEFAULT 0,
    r1 INTEGER DEFAULT 0,
    r2 INTEGER DEFAULT 0,
    mode mode DEFAULT 'auto',
    cfg JSONB DEFAULT '{}'::jsonb,
    up INTEGER DEFAULT 0,
    rssi INTEGER DEFAULT 0,
    CONSTRAINT fk_device FOREIGN KEY (device_id) REFERENCES devices(device_id) ON DELETE CASCADE
);

-- Table: events
CREATE TABLE IF NOT EXISTS events (
    id SERIAL PRIMARY KEY,
    device_id VARCHAR(32) NOT NULL,
    ts TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    kind kind NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    CONSTRAINT fk_event_device FOREIGN KEY (device_id) REFERENCES devices(device_id) ON DELETE CASCADE
);

-- Table: device_settings
CREATE TABLE IF NOT EXISTS device_settings (
    device_id VARCHAR(32) NOT NULL,
    key VARCHAR(50) NOT NULL,
    value JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT NOW(),
    PRIMARY KEY (device_id, key),
    CONSTRAINT fk_setting_device FOREIGN KEY (device_id) REFERENCES devices(device_id) ON DELETE CASCADE
);

-- Indexes
CREATE INDEX IF NOT EXISTS idx_readings_device_ts ON readings (device_id, ts DESC);
CREATE INDEX IF NOT EXISTS idx_events_device_ts ON events (device_id, ts DESC);

-- Grant permissions for asyncpg
GRANT ALL ON ALL TABLES IN PUBLIC TO smartroom;
GRANT ALL ON ALL SEQUENCES IN PUBLIC TO smartroom;