--
-- PostgreSQL database dump
--

\restrict zGIncIwgPN1KQ1idHSa3bYnlFNXBnJaM7aNY1BbukyQTJCYdgT5Vs5sJW2KzxWD

-- Dumped from database version 15.19 (Debian 15.19-0+deb12u1)
-- Dumped by pg_dump version 15.19 (Debian 15.19-0+deb12u1)

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: device_settings; Type: TABLE; Schema: public; Owner: smartroom
--

CREATE TABLE public.device_settings (
    device_id text NOT NULL,
    key text NOT NULL,
    value jsonb NOT NULL,
    updated_at timestamp with time zone DEFAULT now()
);


ALTER TABLE public.device_settings OWNER TO smartroom;

--
-- Name: devices; Type: TABLE; Schema: public; Owner: smartroom
--

CREATE TABLE public.devices (
    device_id text NOT NULL,
    name text DEFAULT ''::text NOT NULL,
    location text,
    pairing_hash text,
    auth_token text,
    enabled boolean DEFAULT true NOT NULL,
    firmware text,
    last_seen timestamp with time zone,
    last_rssi integer,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE public.devices OWNER TO smartroom;

--
-- Name: events; Type: TABLE; Schema: public; Owner: smartroom
--

CREATE TABLE public.events (
    id bigint NOT NULL,
    ts timestamp with time zone DEFAULT now() NOT NULL,
    kind text,
    message text,
    device_id text
);


ALTER TABLE public.events OWNER TO smartroom;

--
-- Name: events_id_seq; Type: SEQUENCE; Schema: public; Owner: smartroom
--

CREATE SEQUENCE public.events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER TABLE public.events_id_seq OWNER TO smartroom;

--
-- Name: events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: smartroom
--

ALTER SEQUENCE public.events_id_seq OWNED BY public.events.id;


--
-- Name: readings; Type: TABLE; Schema: public; Owner: smartroom
--

CREATE TABLE public.readings (
    id bigint NOT NULL,
    ts timestamp with time zone DEFAULT now() NOT NULL,
    temperature real,
    humidity real,
    gas integer,
    light integer,
    sound boolean,
    sound_value integer,
    sound_db real,
    motor1 smallint,
    motor2 smallint,
    relay1 boolean,
    relay2 boolean,
    mode text,
    dht_ok boolean,
    comfort smallint,
    device_id text DEFAULT 'smartroom-01'::text
);


ALTER TABLE public.readings OWNER TO smartroom;

--
-- Name: readings_id_seq; Type: SEQUENCE; Schema: public; Owner: smartroom
--

CREATE SEQUENCE public.readings_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER TABLE public.readings_id_seq OWNER TO smartroom;

--
-- Name: readings_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: smartroom
--

ALTER SEQUENCE public.readings_id_seq OWNED BY public.readings.id;


--
-- Name: settings; Type: TABLE; Schema: public; Owner: smartroom
--

CREATE TABLE public.settings (
    key text NOT NULL,
    value jsonb NOT NULL,
    updated_at timestamp with time zone DEFAULT now()
);


ALTER TABLE public.settings OWNER TO smartroom;

--
-- Name: events id; Type: DEFAULT; Schema: public; Owner: smartroom
--

ALTER TABLE ONLY public.events ALTER COLUMN id SET DEFAULT nextval('public.events_id_seq'::regclass);


--
-- Name: readings id; Type: DEFAULT; Schema: public; Owner: smartroom
--

ALTER TABLE ONLY public.readings ALTER COLUMN id SET DEFAULT nextval('public.readings_id_seq'::regclass);


--
-- Name: device_settings device_settings_pkey; Type: CONSTRAINT; Schema: public; Owner: smartroom
--

ALTER TABLE ONLY public.device_settings
    ADD CONSTRAINT device_settings_pkey PRIMARY KEY (device_id, key);


--
-- Name: devices devices_pkey; Type: CONSTRAINT; Schema: public; Owner: smartroom
--

ALTER TABLE ONLY public.devices
    ADD CONSTRAINT devices_pkey PRIMARY KEY (device_id);


--
-- Name: events events_pkey; Type: CONSTRAINT; Schema: public; Owner: smartroom
--

ALTER TABLE ONLY public.events
    ADD CONSTRAINT events_pkey PRIMARY KEY (id);


--
-- Name: readings readings_pkey; Type: CONSTRAINT; Schema: public; Owner: smartroom
--

ALTER TABLE ONLY public.readings
    ADD CONSTRAINT readings_pkey PRIMARY KEY (id);


--
-- Name: settings settings_pkey; Type: CONSTRAINT; Schema: public; Owner: smartroom
--

ALTER TABLE ONLY public.settings
    ADD CONSTRAINT settings_pkey PRIMARY KEY (key);


--
-- Name: events_device_ts_idx; Type: INDEX; Schema: public; Owner: smartroom
--

CREATE INDEX events_device_ts_idx ON public.events USING btree (device_id, ts DESC);


--
-- Name: events_ts_idx; Type: INDEX; Schema: public; Owner: smartroom
--

CREATE INDEX events_ts_idx ON public.events USING btree (ts DESC);


--
-- Name: readings_device_ts_idx; Type: INDEX; Schema: public; Owner: smartroom
--

CREATE INDEX readings_device_ts_idx ON public.readings USING btree (device_id, ts DESC);


--
-- Name: readings_ts_idx; Type: INDEX; Schema: public; Owner: smartroom
--

CREATE INDEX readings_ts_idx ON public.readings USING btree (ts DESC);


--
-- PostgreSQL database dump complete
--

\unrestrict zGIncIwgPN1KQ1idHSa3bYnlFNXBnJaM7aNY1BbukyQTJCYdgT5Vs5sJW2KzxWD

