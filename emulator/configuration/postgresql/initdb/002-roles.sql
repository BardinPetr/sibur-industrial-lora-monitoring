-- ChirpStack подключается не суперпользователем: в schema public сам применяет миграции Diesel.
create role chirpstack with login password 'chirpstack';

grant connect on database chirpstack to chirpstack;
grant usage, create on schema public to chirpstack;
