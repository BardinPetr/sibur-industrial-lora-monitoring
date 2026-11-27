-- Одна Timescale = наша база. ChirpStack живёт в public, Даниил — в schema sibur.
-- Роль chirpstack не суперпользователь и не имеет прав на sibur → миграции ChirpStack нашу часть не трогают.

create role chirpstack with login password 'chirpstack';
create role sibur with login password 'sibur';

grant connect on database chirpstack to chirpstack;
grant connect on database chirpstack to sibur;

grant usage, create on schema public to chirpstack;
grant usage on schema public to sibur;

-- Когда ChirpStack накатит device/gateway, Даниил сразу может читать (JOIN).
alter default privileges for role chirpstack in schema public
    grant select on tables to sibur;

create schema sibur authorization sibur;
revoke all on schema sibur from public;
revoke all on schema sibur from chirpstack;
grant all on schema sibur to sibur;
grant usage on schema sibur to sibur;

-- Учебный набросок схемы Даниила (bd_photo.png). instances.dev_eui — мост к public.device.
set role sibur;

create table sibur.productions (
    id          serial primary key,
    name        text not null,
    description text
);

create table sibur.rooms (
    id            serial primary key,
    production_id int not null references sibur.productions (id),
    name          text not null,
    description   text
);

create table sibur.cabinets (
    id          serial primary key,
    room_id     int not null references sibur.rooms (id),
    name        text not null,
    description text,
    is_room     boolean not null default false
);

create table sibur.instances (
    id          serial primary key,
    name        text not null,
    description text,
    -- связь с ChirpStack public.device(dev_eui); в боевой схеме Даниила может лежать иначе
    dev_eui     bytea unique
);

create table sibur.parameters (
    id        serial primary key,
    name      text not null,
    data_type text not null,
    unit      text
);

create table sibur.instance_parameters (
    id           serial primary key,
    instance_id  int not null references sibur.instances (id),
    parameter_id int not null references sibur.parameters (id),
    description  text
);

create table sibur.measurement_point (
    id          serial primary key,
    cabinet_id  int not null references sibur.cabinets (id),
    instance_id int not null references sibur.instances (id),
    name        text not null
);

create table sibur.measurements (
    id                    bigserial,
    instance_parameter_id int not null references sibur.instance_parameters (id),
    value_int             bigint,
    value_float           double precision,
    value_bool            boolean,
    received_at           timestamptz not null,
    measured_at           timestamptz not null,
    primary key (id, measured_at)
);

reset role;

-- hypertable от суперпользователя (роль sibur обычно без прав на create_hypertable)
select create_hypertable('sibur.measurements', 'measured_at', if_not_exists => true);

-- Сид: одно производство / шкаф и два учебных DevEUI из research/devices.json
set role sibur;

insert into sibur.productions (name, description)
values ('стенд', 'учебное производство');

insert into sibur.rooms (production_id, name)
values (1, 'цех-1');

insert into sibur.cabinets (room_id, name, description)
values (1, 'шкаф-1', 'эмулятор sim.py --cabinet');

insert into sibur.instances (name, description, dev_eui) values
    ('СИ-23 #1', 'учебный', decode('0011223344556601', 'hex')),
    ('СИ-23 #2', 'учебный', decode('0011223344556602', 'hex'));

insert into sibur.parameters (name, data_type, unit) values
    ('temperature', 'float', 'C'),
    ('status', 'bool', null);

insert into sibur.instance_parameters (instance_id, parameter_id, description) values
    (1, 1, 'температура'),
    (1, 2, 'статус'),
    (2, 1, 'температура');

insert into sibur.measurement_point (cabinet_id, instance_id, name) values
    (1, 1, 'точка-1'),
    (1, 2, 'точка-2');

-- Маркер «наша часть жива»: ChirpStack не должен это стереть
insert into sibur.measurements (instance_parameter_id, value_float, received_at, measured_at)
values (1, 21.5, now(), now());

reset role;
