\i /opt/vertica/packages/kafka/ddl/install.sql

CREATE TABLE measurements (
    tag VARCHAR(128) NOT NULL,
    value FLOAT NOT NULL,
    unit VARCHAR(16) NOT NULL
);

CREATE PROCEDURE read_kafka() LANGUAGE PLvSQL AS $$
BEGIN
    -- -3 продолжает чтение с позиции группы в партиции 0.
    PERFORM COPY measurements
        SOURCE KafkaSource(brokers='kafka:9092', stream='measurements|0|-3',
                           group_id='vertica-demo', stop_on_eof=true)
        PARSER KafkaJSONParser() ABORT ON ERROR NO COMMIT;
END;
$$;

CREATE SCHEDULE every_minute USING CRON '* * * * *';
CREATE TRIGGER load_measurements ON SCHEDULE every_minute
    EXECUTE PROCEDURE read_kafka() AS DEFINER;
