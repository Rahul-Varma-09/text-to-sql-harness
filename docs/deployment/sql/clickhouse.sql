-- Text-to-SQL harness: ClickHouse warehouse databases and tables for a new ClickHouse VM.
-- A copy of the warehouse's exported DDL (testkit/seed/bronze_silver_schema.sql: databases
-- bronze and silver, 129 tables, 5 materialized views). The harness only reads the warehouse
-- and creates nothing in it; on an existing warehouse, skip this file.
-- No users, roles, grants or row policies: the DBA creates the read-only login the harness
-- queries as (SOURCE__DW_CH__USER, SOURCE__DW_CH__ROLE) and its row policies.
--
-- Run:  clickhouse-client --host <ch-host> --port 9000 --user <dba> --ask-password \
--         --multiquery < clickhouse.sql
-- Then load the data with your own pipelines.

-- Schema only (no data): ClickHouse databases bronze, silver
-- Source: dev-clickhouse (ClickHouse 25.8.1.5101), exported 2026-12-01 07:17 UTC
-- Objects: 129 tables, 5 materialized views
-- Order: databases, tables (bronze, then silver), then materialized views.
-- Run with: clickhouse-client --multiquery < this_file.sql   (needs CREATE DATABASE / CREATE TABLE / CREATE VIEW rights)
-- Corrected so it can be created (see the comment above it): silver.sz_da_badge_unlock_mv

CREATE DATABASE IF NOT EXISTS bronze ENGINE = Atomic;
CREATE DATABASE IF NOT EXISTS silver ENGINE = Atomic;

-- ======================================================================
-- Tables in bronze
-- ======================================================================

-- bronze.bz_biomax_employee_daily_attendance (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_biomax_employee_daily_attendance
(
    `batch_id` String,
    `created_ts` DateTime64(3) DEFAULT now64(3),
    `created_by` String,
    `EmployeeCode` String,
    `LogDate` String,
    `LogTime` String,
    `log_date` Date MATERIALIZED toDate(parseDateTimeBestEffort(LogDate))
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(log_date)
PRIMARY KEY log_date
ORDER BY (log_date, created_ts)
SETTINGS index_granularity = 8192;

-- bronze.bz_customer_feedback (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_customer_feedback
(
    `feedback_id` String,
    `event_type` String,
    `event_time` DateTime,
    `raw_payload` String,
    `processed_ts` DateTime DEFAULT now()
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(event_time)
ORDER BY (feedback_id, event_time)
SETTINGS index_granularity = 8192;

-- bronze.bz_da_engagement_events (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_da_engagement_events
(
    `context` String,
    `event` String
)
ENGINE = MergeTree
ORDER BY tuple()
SETTINGS index_granularity = 8192;

-- bronze.bz_da_productivity (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_da_productivity
(
    `context` String,
    `event` String,
    `eventTS` String,
    `created_ts` DateTime DEFAULT now(),
    `event_dt` DateTime MATERIALIZED parseDateTimeBestEffortOrNull(eventTS),
    `event_date` Date MATERIALIZED toDate(event_dt)
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(event_date)
PRIMARY KEY event_date
ORDER BY (event_date, created_ts)
SETTINGS index_granularity = 8192;

-- bronze.bz_da_rating (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_da_rating
(
    `id` String,
    `event_type` String,
    `event_time` DateTime,
    `raw_payload` String,
    `updated_ts` DateTime DEFAULT now()
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(event_time)
ORDER BY (id, event_time)
SETTINGS index_granularity = 8192;

-- bronze.bz_driver (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_driver
(
    `driver_id` String,
    `event_type` Nullable(String),
    `event_time` DateTime,
    `raw_payload` Nullable(String)
)
ENGINE = MergeTree
ORDER BY (driver_id, event_time)
SETTINGS index_granularity = 8192;

-- bronze.bz_employee_biomax_attendance (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_employee_biomax_attendance
(
    `employee_code` String,
    `raw_payload` String,
    `event_ts` DateTime
)
ENGINE = ReplacingMergeTree(event_ts)
ORDER BY (employee_code, event_ts)
SETTINGS index_granularity = 8192;

-- bronze.bz_employee_roster (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_employee_roster
(
    `batch_id` String,
    `created_by` String,
    `event_date` Date,
    `shift_date` String,
    `shift_code` String,
    `fc_code` String,
    `doj` Nullable(String),
    `employee_code` String,
    `employee_name` Nullable(String),
    `employee_type` Nullable(String),
    `designation` Nullable(String),
    `created_ts` DateTime DEFAULT now()
)
ENGINE = MergeTree
ORDER BY (batch_id, event_date)
SETTINGS index_granularity = 8192;

-- bronze.bz_enterprise_employee (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_enterprise_employee
(
    `created_ts` DateTime DEFAULT now(),
    `keyspace` String,
    `tablename` String,
    `triggerdate` String,
    `triggertime` String,
    `rows` String,
    `key` String,
    `partitionDeleted` String,
    `event_dt` DateTime MATERIALIZED parseDateTimeBestEffortOrNull(concat(triggerdate, ' ', triggertime)),
    `event_date` Date MATERIALIZED toDate(event_dt)
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(event_date)
PRIMARY KEY event_date
ORDER BY (event_date, created_ts)
SETTINGS index_granularity = 8192;

-- bronze.bz_fc_mapping (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_fc_mapping
(
    `FC_CODE` String,
    `FIRST_FC` String,
    `JITCode` String,
    `Description` String,
    `Location` String,
    `City` String,
    `Type` String,
    `City_Type` String
)
ENGINE = MergeTree
ORDER BY FC_CODE
SETTINGS index_granularity = 8192;

-- bronze.bz_fc_master (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_fc_master
(
    `fc_code` String,
    `raw_payload` String,
    `event_time` DateTime
)
ENGINE = MergeTree
ORDER BY fc_code
SETTINGS index_granularity = 8192;

-- bronze.bz_fc_productivity (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_fc_productivity
(
    `context` String,
    `event` String,
    `eventTS` String,
    `created_ts` DateTime DEFAULT now(),
    `event_dt` DateTime MATERIALIZED parseDateTimeBestEffortOrNull(eventTS),
    `event_date` Date MATERIALIZED toDate(event_dt)
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(event_date)
PRIMARY KEY event_date
ORDER BY (event_date, created_ts)
SETTINGS index_granularity = 8192;

-- bronze.bz_fcscorecardview (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_fcscorecardview
(
    `batch_id` String,
    `created_by` String,
    `event_json` String,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = MergeTree
ORDER BY batch_id
SETTINGS index_granularity = 8192;

-- bronze.bz_items (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_items
(
    `id` String,
    `sales_order_id` String,
    `event_time` DateTime,
    `raw_payload` Nullable(String)
)
ENGINE = MergeTree
ORDER BY (id, sales_order_id, event_time)
SETTINGS index_granularity = 8192;

-- bronze.bz_items_temp (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_items_temp
(
    `id` String,
    `shipment_id` String,
    `event_time` DateTime,
    `raw_payload` Nullable(String)
)
ENGINE = MergeTree
ORDER BY (id, shipment_id, event_time)
SETTINGS index_granularity = 8192;

-- bronze.bz_monthly_da_incentive (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_monthly_da_incentive
(
    `id` String,
    `event_type` String,
    `event_time` DateTime,
    `raw_payload` String,
    `updated_ts` DateTime DEFAULT now()
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(event_time)
ORDER BY (id, event_time)
SETTINGS index_granularity = 8192;

-- bronze.bz_pincode_complexity_mapping (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_pincode_complexity_mapping
(
    `id` String,
    `fc_code` String,
    `pincode` String,
    `raw_payload` String,
    `event_time` DateTime
)
ENGINE = MergeTree
ORDER BY (fc_code, pincode, event_time)
SETTINGS index_granularity = 8192;

-- bronze.bz_product_order_hd (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_product_order_hd
(
    `batch_id` String,
    `created_by` String,
    `event_date` Date,
    `ORDER_DATE` String,
    `ORDER_TIME` String,
    `ORDERS_ID` String,
    `MEMBER_ID` String,
    `LOGONID` String,
    `FIRST_ORDER` String,
    `SLOT_DATE` String,
    `SLOT` String,
    `PICKUP_TYPE` String,
    `PICKUP_NODE` String,
    `PINCODE` String,
    `CART_TOTAL` Float64,
    `DELIVERY_CHARGES` Float64,
    `TOTAL_PRICE` Float64,
    `PAYMENT_TYPE` String,
    `LINE_ITEMS` String,
    `TOTAL_QTY` Int32,
    `ORDER_TYPE` String,
    `ORMORDER` String,
    `MERGED_VALUE` String,
    `FORM_FACTOR` String,
    `FC_CODE` String,
    `YEAR` Int32,
    `MONTH` Int32,
    `CITY` String,
    `created_ts` DateTime
)
ENGINE = MergeTree
ORDER BY created_ts
SETTINGS index_granularity = 8192;

-- bronze.bz_product_order_pup (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_product_order_pup
(
    `batch_id` String,
    `created_by` String,
    `event_date` Date,
    `ORDER_DATE` String,
    `ORDER_TIME` String,
    `ORDERS_ID` String,
    `MEMBER_ID` String,
    `LOGONID` String,
    `FIRST_ORDER` String,
    `SLOT_DATE` String,
    `SLOT` String,
    `PICKUP_TYPE` String,
    `PICKUP_NODE` String,
    `PINCODE` String,
    `CART_TOTAL` Float64,
    `DELIVERY_CHARGES` Float64,
    `TOTAL_PRICE` Float64,
    `PAYMENT_TYPE` String,
    `LINE_ITEMS` String,
    `TOTAL_QTY` Int32,
    `ORDER_TYPE` String,
    `ORMORDER` String,
    `MERGED_VALUE` String,
    `FORM_FACTOR` String,
    `FC_CODE` String,
    `YEAR` Int32,
    `MONTH` Int32,
    `CITY` String,
    `created_ts` DateTime
)
ENGINE = MergeTree
ORDER BY created_ts
SETTINGS index_granularity = 8192;

-- bronze.bz_ramco_employee (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_ramco_employee
(
    `batch_id` String,
    `event_date` Date,
    `created_ts` DateTime DEFAULT now(),
    `created_by` String,
    `master_ou_code` Nullable(String),
    `employee_code` String,
    `employee_code_pre` Nullable(String),
    `modoption` Nullable(String),
    `effromdate` Nullable(String),
    `assgntype` Nullable(String),
    `date_of_join` Nullable(String),
    `employee_f_name` Nullable(String),
    `employee_l_name` Nullable(String),
    `po_sow` Nullable(String),
    `date_of_birth` Nullable(String),
    `photo` Nullable(String),
    `gender` Nullable(String),
    `maritalstatus` Nullable(String),
    `nationality` Nullable(String),
    `religion` Nullable(String),
    `active` Nullable(String),
    `department` Nullable(String),
    `designation` Nullable(String),
    `gradeset` Nullable(String),
    `grade` Nullable(String),
    `job_hdn` Nullable(String),
    `hrwrkloc` Nullable(String),
    `bloodgrp` Nullable(String),
    `pri_govtid_aadharno` Nullable(String),
    `esicno` Nullable(String),
    `qulification` Nullable(String),
    `pri_addr1` Nullable(String),
    `pri_addr2` Nullable(String),
    `pre_country` Nullable(String),
    `pre_state` Nullable(String),
    `pre_town` Nullable(String),
    `pre_city` Nullable(String),
    `pre_zip` Nullable(String),
    `pre_mobile` Nullable(String),
    `cur_addr1` Nullable(String),
    `cur_addr2` Nullable(String),
    `cur_addr3` Nullable(String),
    `country` Nullable(String),
    `city` Nullable(String),
    `state` Nullable(String),
    `town` Nullable(String),
    `old_emp_code` Nullable(String),
    `sub_loc` Nullable(String),
    `zip` Nullable(String),
    `mobile` Nullable(String),
    `emerg_name` Nullable(String),
    `rel_emerg_con` Nullable(String),
    `emerg_con_mobile` Nullable(String),
    `bank_name` Nullable(String),
    `ifsc_code` Nullable(String),
    `acc_no` Nullable(String),
    `esi_eligibility` Nullable(String),
    `UAN_no` Nullable(String),
    `bloodgrp_cd` Nullable(String),
    `supplier_code` Nullable(String),
    `service_code` Nullable(String),
    `service_desc` Nullable(String),
    `emp_type_code` Nullable(String),
    `pmpry` Nullable(String),
    `domicile_state` Nullable(String),
    `eff_till_date` Nullable(String),
    `rejection_remarks` Nullable(String),
    `last_available_date` Nullable(String),
    `Employeer_Reason` Nullable(String),
    `Employee_Reason` Nullable(String),
    `Blacklisted` Nullable(String),
    `SAP_ID` Nullable(String),
    `RSoft_ID` Nullable(String),
    `Modification_Remarks` Nullable(String),
    `Back_Dated_Hiring_Remarks` Nullable(String),
    `Physical_Status` Nullable(String),
    `ERT` Nullable(String),
    `Medical_Chekup_From_Date` Nullable(String),
    `Medical_Chekup_To_Date` Nullable(String),
    `PAN_Number` Nullable(String),
    `Work_experience` Nullable(String),
    `TP_Code` Nullable(String),
    `Source_of_Recruitment` Nullable(String),
    `Family_Member_1` Nullable(String),
    `Member_1_Relationship` Nullable(String),
    `Member_1_DOB` Nullable(String),
    `Member_1_Nominee_Percentage` Nullable(String),
    `Family_Member_2` Nullable(String),
    `Member_2_Relationship` Nullable(String),
    `Member_2_DOB` Nullable(String),
    `Member_2_Nominee_Percentage` Nullable(String),
    `Family_Member_3` Nullable(String),
    `Member_3_Relationship` Nullable(String),
    `Member_3_DOB` Nullable(String),
    `Member_3_Nominee_Percentage` Nullable(String),
    `Family_Member_4` Nullable(String),
    `Member_4_Relationship` Nullable(String),
    `Member_4_DOB` Nullable(String),
    `Member_4_Nominee_Percentage` Nullable(String),
    `Family_Member_5` Nullable(String),
    `Member_5_Relationship` Nullable(String),
    `Member_5_DOB` Nullable(String),
    `Member_5_Nominee_Percentage` Nullable(String),
    `Contract_date` Nullable(String),
    `FOSTAC` Nullable(String)
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(event_date)
PRIMARY KEY event_date
ORDER BY (event_date, created_ts)
SETTINGS index_granularity = 8192;

-- bronze.bz_ramco_employee_shift (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_ramco_employee_shift
(
    `batch_id` String,
    `event_date` Date,
    `created_ts` DateTime DEFAULT now(),
    `created_by` String,
    `shift_code` String,
    `shift_description` String,
    `Alias` String,
    `start_time` String,
    `end_time` String
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(event_date)
PRIMARY KEY (event_date, shift_code)
ORDER BY (event_date, shift_code)
SETTINGS index_granularity = 8192;

-- bronze.bz_region (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_region
(
    `context` String,
    `event` String,
    `eventTS` String,
    `created_ts` DateTime DEFAULT now(),
    `event_dt` DateTime MATERIALIZED parseDateTimeBestEffortOrNull(eventTS),
    `event_date` Date MATERIALIZED toDate(event_dt)
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(event_date)
PRIMARY KEY event_date
ORDER BY (event_date, created_ts)
SETTINGS index_granularity = 8192;

-- bronze.bz_resource_level_productivity (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_resource_level_productivity
(
    `context` String,
    `event` String,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = MergeTree
ORDER BY created_ts
SETTINGS index_granularity = 8192;

-- bronze.bz_resource_productivity_pc (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_resource_productivity_pc
(
    `context` String,
    `event` String,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = MergeTree
ORDER BY created_ts
SETTINGS index_granularity = 8192;

-- bronze.bz_shipment (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_shipment
(
    `shipment_id` String,
    `order_id` String,
    `event_type` Nullable(String),
    `event_ts` DateTime,
    `raw_payload` Nullable(String)
)
ENGINE = MergeTree
ORDER BY (shipment_id, order_id, event_ts)
SETTINGS index_granularity = 8192;

-- bronze.bz_shipment_cdc (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_shipment_cdc
(
    `shipment_id` String,
    `event_type` Nullable(String),
    `event_ts` DateTime,
    `raw_payload` Nullable(String)
)
ENGINE = MergeTree
ORDER BY (shipment_id, event_ts)
SETTINGS index_granularity = 8192;

-- bronze.bz_shopper_productivity (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_shopper_productivity
(
    `context` String,
    `event` String,
    `eventTS` String,
    `created_ts` DateTime DEFAULT now(),
    `event_dt` DateTime MATERIALIZED parseDateTimeBestEffortOrNull(eventTS),
    `event_date` Date MATERIALIZED toDate(event_dt)
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(event_date)
PRIMARY KEY event_date
ORDER BY (event_date, created_ts)
SETTINGS index_granularity = 8192;

-- bronze.bz_transporter (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_transporter
(
    `transporter_id` String,
    `event_type` Nullable(String),
    `event_time` DateTime,
    `raw_payload` Nullable(String)
)
ENGINE = MergeTree
ORDER BY (transporter_id, event_time)
SETTINGS index_granularity = 8192;

-- bronze.bz_trip (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_trip
(
    `trip_id` String,
    `event_type` String,
    `event_ts` DateTime,
    `raw_payload` String
)
ENGINE = MergeTree
ORDER BY (trip_id, event_ts)
SETTINGS index_granularity = 8192;

-- bronze.bz_trip_scan_data (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_trip_scan_data
(
    `batch_id` String,
    `created_by` String,
    `event_json` String,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(created_ts)
ORDER BY (batch_id, created_ts)
SETTINGS index_granularity = 8192;

-- bronze.bz_vehicle (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_vehicle
(
    `vehicle_id` String,
    `event_type` Nullable(String),
    `raw_payload` Nullable(String),
    `event_ts` DateTime('UTC')
)
ENGINE = MergeTree
ORDER BY (vehicle_id, event_ts)
SETTINGS index_granularity = 8192;

-- bronze.bz_vehicle_checkin (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_vehicle_checkin
(
    `checkin_id` String,
    `event_type` Nullable(String),
    `raw_payload` Nullable(String),
    `event_ts` DateTime('UTC')
)
ENGINE = MergeTree
ORDER BY (checkin_id, event_ts)
SETTINGS index_granularity = 8192;

-- bronze.bz_vehicle_productivity (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_vehicle_productivity
(
    `context` String,
    `event` String,
    `eventTS` String,
    `created_ts` DateTime DEFAULT now(),
    `event_dt` DateTime MATERIALIZED parseDateTimeBestEffortOrNull(eventTS),
    `event_date` Date MATERIALIZED toDate(event_dt)
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(event_date)
PRIMARY KEY event_date
ORDER BY (event_date, created_ts)
SETTINGS index_granularity = 8192;

-- bronze.bz_vehicle_type (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_vehicle_type
(
    `vehicletype_id` String,
    `event_type` Nullable(String),
    `raw_payload` Nullable(String),
    `event_ts` DateTime('UTC')
)
ENGINE = MergeTree
ORDER BY (vehicletype_id, event_ts)
SETTINGS index_granularity = 8192;

-- bronze.bz_wfm_ed_status_updates (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.bz_wfm_ed_status_updates
(
    `employee_id` String,
    `raw_payload` String,
    `event_ts` DateTime,
    `event_type` String,
    `created_ts` DateTime
)
ENGINE = MergeTree
ORDER BY (employee_id, event_ts)
SETTINGS index_granularity = 8192;

-- bronze.event_processing_exceptions (MergeTree)
CREATE TABLE IF NOT EXISTS bronze.event_processing_exceptions
(
    `id` String,
    `source_topic` String,
    `source_partition` Int32,
    `source_offset` Int64,
    `error_type` String,
    `error_message` String,
    `event_time` Nullable(DateTime),
    `retry_count` Int32 DEFAULT 0,
    `is_reprocessed` Int32 DEFAULT 0,
    `payload` Nullable(String),
    `schema_version` String DEFAULT '',
    `flink_job_name` String
)
ENGINE = MergeTree
ORDER BY (source_topic, error_type, id)
SETTINGS index_granularity = 8192;

-- ======================================================================
-- Tables in silver
-- ======================================================================

-- silver.customer_master (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.customer_master
(
    `batch_id` String,
    `customer_id` Int64,
    `email` Nullable(String),
    `first_name` Nullable(String),
    `last_name` Nullable(String),
    `phone` String,
    `city` Nullable(String),
    `state` Nullable(String),
    `country` Nullable(String),
    `postal_code` Nullable(String),
    `registration_date` Nullable(DateTime),
    `total_orders` Int32 DEFAULT 0,
    `total_revenue` Decimal(15, 2) DEFAULT 0,
    `avg_order_value` Decimal(10, 2) DEFAULT 0,
    `first_order_date` Nullable(Date),
    `last_order_date` Nullable(Date),
    `days_since_last_order` Nullable(Int32),
    `cancelled_orders` Int32 DEFAULT 0,
    `returned_orders` Int32 DEFAULT 0,
    `cancel_rate` Decimal(5, 2) DEFAULT 0,
    `return_rate` Decimal(5, 2) DEFAULT 0,
    `customer_score` Int32 DEFAULT 0,
    `customer_segment` String DEFAULT 'NEW',
    `is_active` UInt8 DEFAULT 1,
    `oms_updated_at` Nullable(DateTime),
    `created_by` String,
    `crm_updated_at` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(crm_updated_at)
ORDER BY customer_id
SETTINGS index_granularity = 8192;

-- silver.fc_mapping (MergeTree)
CREATE TABLE IF NOT EXISTS silver.fc_mapping
(
    `fc_code` String,
    `first_fc` String,
    `jit_code` String,
    `description` String,
    `location` String,
    `city` String,
    `type` String,
    `city_type` String
)
ENGINE = MergeTree
ORDER BY fc_code
SETTINGS index_granularity = 8192;

-- silver.multi_trip_incentive_rule_config (MergeTree)
CREATE TABLE IF NOT EXISTS silver.multi_trip_incentive_rule_config
(
    `fc_code` LowCardinality(String),
    `start_day_of_month` UInt8,
    `end_day_of_month` UInt8,
    `shipment_delivery_threshold_day` UInt16,
    `incentive_per_shipment` UInt16,
    `is_active` Int8,
    `resource_type` LowCardinality(String),
    `created_at` DateTime DEFAULT now()
)
ENGINE = MergeTree
ORDER BY fc_code
SETTINGS index_granularity = 8192;

-- silver.oms_order_address (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.oms_order_address
(
    `batch_id` String,
    `id` UInt64,
    `order_no` String,
    `customer_id` Nullable(String),
    `customer_phone_no` Nullable(String),
    `ship_to_key` Nullable(String),
    `mobile_phone` Nullable(String),
    `address_line1` Nullable(String),
    `address_line2` Nullable(String),
    `address_line3` Nullable(String),
    `address_line4` Nullable(String),
    `address_line5` Nullable(String),
    `address_line6` Nullable(String),
    `city` Nullable(String),
    `state` Nullable(String),
    `zip_code` Nullable(String),
    `address_normalized` Nullable(String),
    `created_by` String,
    `created_at` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(created_at)
ORDER BY order_no
SETTINGS index_granularity = 8192;

-- silver.order_summary (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.order_summary
(
    `batch_id` String,
    `order_id` String,
    `customer_id` Int64,
    `order_date` Date,
    `order_timestamp` DateTime,
    `order_value` Decimal(12, 2),
    `discount_amount` Decimal(10, 2) DEFAULT 0,
    `tax_amount` Decimal(10, 2) DEFAULT 0,
    `shipping_amount` Decimal(10, 2) DEFAULT 0,
    `total_amount` Decimal(12, 2),
    `order_status` String,
    `payment_method` Nullable(String),
    `is_cancelled` UInt8 DEFAULT 0,
    `is_returned` UInt8 DEFAULT 0,
    `oms_updated_at` Nullable(DateTime),
    `created_by` String,
    `crm_loaded_at` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(crm_loaded_at)
ORDER BY order_id
SETTINGS index_granularity = 8192;

-- silver.resource_type_table (MergeTree)
CREATE TABLE IF NOT EXISTS silver.resource_type_table
(
    `resource_type` String,
    `created_at` DateTime DEFAULT now()
)
ENGINE = MergeTree
ORDER BY resource_type
SETTINGS index_granularity = 8192;

-- silver.sz_article (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_article
(
    `article_id` String,
    `name` Nullable(String),
    `desc` Nullable(String),
    `type` String,
    `length` UInt16,
    `width` UInt16,
    `height` UInt16,
    `weight` UInt32,
    `created_at` DateTime DEFAULT now(),
    `updated_at` DateTime DEFAULT now(),
    `created_by` Nullable(String),
    `updated_by` Nullable(String)
)
ENGINE = ReplacingMergeTree(created_at)
ORDER BY article_id
SETTINGS index_granularity = 8192;

-- silver.sz_article_incentive_rules (MergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_article_incentive_rules
(
    `fc_code` LowCardinality(String),
    `resource_type` LowCardinality(String),
    `effective_from` Date,
    `effective_till` Date,
    `article_weight_threshold` UInt16,
    `incentive_amount` UInt16,
    `is_active` UInt8,
    `event_time` DateTime DEFAULT now()
)
ENGINE = MergeTree
PARTITION BY fc_code
ORDER BY (fc_code, resource_type)
SETTINGS index_granularity = 8192;

-- silver.sz_boxes (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_boxes
(
    `batch_id` String,
    `created_by` String,
    `boxid` String,
    `cluster` String,
    `createdts` DateTime,
    `dispatchbayid` String,
    `exceptioninloading` String,
    `exceptioninreceiving` String,
    `expectedreceivingts` DateTime,
    `fccode` String,
    `isreceivedatplant` String,
    `loadedby` String,
    `loadedts` DateTime,
    `outbounddeliveryid` String,
    `plantcode` String,
    `prnumber` String,
    `receivedconfts` DateTime,
    `receivedts` DateTime,
    `sapstatus` String,
    `staginglocation` String,
    `status` String,
    `statuscode` String,
    `toids` String,
    `totype` String,
    `tripid` String,
    `unloadedts` DateTime,
    `updatedts` DateTime,
    `waveid` String,
    `wmsstatus` String,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree
PARTITION BY toYYYYMM(createdts)
ORDER BY boxid
SETTINGS index_granularity = 8192;

-- silver.sz_customer_feedback (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_customer_feedback
(
    `feedback_id` String,
    `customer_contact_no` String,
    `customer_name` String,
    `employee_id` String,
    `employment_type` String,
    `user_id` String,
    `employee_name` String,
    `employee_pu_pe_rating_value` Int32,
    `employee_shipment_type` String,
    `delivery_pincode` String,
    `delivery_plant` String,
    `edc_id` String,
    `employee_code` String,
    `employee_joining_date` Date,
    `fc_code` String,
    `feedback_comments` String,
    `feedback_date` Date,
    `feedback_entry_type` String,
    `feedback_month` Int32,
    `feedback_time` String,
    `feedback_type` String,
    `milk_purchase` String,
    `mobile_device_id` String,
    `order_id` String,
    `overall_service_rating_value` Int32,
    `pay_mode` String,
    `pick_type` String,
    `pup_code` String,
    `pup_name` String,
    `shipment_id` String,
    `skipped_by_user` String,
    `slot_date` Date,
    `slot_time` String,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(created_ts)
PARTITION BY toYYYYMM(feedback_date)
ORDER BY (feedback_id, shipment_id, order_id, feedback_date)
SETTINGS index_granularity = 8192;

-- silver.sz_customer_penalty (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_customer_penalty
(
    `fc_code` LowCardinality(String),
    `shipment_id` String,
    `log_date` Date,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(created_ts)
PARTITION BY toYYYYMM(log_date)
ORDER BY (fc_code, shipment_id)
SETTINGS index_granularity = 8192;

-- silver.sz_customer_shipment_penalties (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_customer_shipment_penalties
(
    `delivery_date` Date,
    `fc_code` LowCardinality(String),
    `shipment_id` String,
    `trip_id` String,
    `da_id` String,
    `event_time` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(event_time)
ORDER BY (shipment_id, da_id)
SETTINGS index_granularity = 8192;

-- silver.sz_da_daily_incentive (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_da_daily_incentive
(
    `fc_code` LowCardinality(String),
    `log_date` Date,
    `da_id` String,
    `da_name` String,
    `employee_job_type` LowCardinality(String),
    `total_trips_count` Int32,
    `low_complexity_shipments_count` Int32,
    `medium_complexity_shipments_count` Int32,
    `high_complexity_shipments_count` Int32,
    `total_delivered_shipments_count` Int32,
    `fc_name` LowCardinality(String),
    `multi_trip_incentive` Int32,
    `weight_based_articles_qty_delivered` Int32,
    `weight_based_incentive` Int32,
    `early_delivery_penalty` Int32,
    `early_delivery_penalty_count` Int32,
    `customer_complaint_penalty_count` Int32,
    `customer_complaint_penalty` Int32,
    `event_time` DateTime,
    `cycle_month` Int32,
    `resource_type` String,
    `da_tenure` String,
    `multi_trip_incentive_count` UInt32 DEFAULT 0
)
ENGINE = ReplacingMergeTree(event_time)
PARTITION BY fc_code
ORDER BY (fc_code, log_date, da_id)
SETTINGS index_granularity = 8192;

-- silver.sz_da_incentive_rules (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_da_incentive_rules
(
    `fc_code` LowCardinality(String),
    `effective_from` Date,
    `effective_till` Date,
    `resource_type` LowCardinality(String),
    `employment_type` LowCardinality(String),
    `da_tenure` LowCardinality(String),
    `fc_tenure` LowCardinality(String),
    `monthly_shipment_threshold` UInt16,
    `high_complexity_incentive` UInt16,
    `medium_complexity_incentive` UInt16,
    `low_complexity_incentive` UInt16,
    `multitrip_shipment_threshold` UInt16,
    `multitrip_incentive` UInt16,
    `monthly_attendance_incentive_cap` UInt16,
    `is_active` UInt8,
    `updated_by` LowCardinality(String),
    `updated_date` Date,
    `sdp_ticket_id` Nullable(String),
    `event_time` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(event_time)
PARTITION BY toYYYYMM(effective_from)
ORDER BY (fc_code, effective_from, resource_type, employment_type, da_tenure, fc_tenure)
SETTINGS index_granularity = 8192;

-- silver.sz_da_productivity (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_da_productivity
(
    `log_date` Date,
    `fc_code` LowCardinality(String),
    `fc_name` LowCardinality(String),
    `distinct_das` Int32,
    `distinct_full_time_das` Int32,
    `distinct_part_time_das` Int32,
    `distinct_dcd` Int32,
    `hd_delivered_orders_count` Int32,
    `hd_full_time_delivered_orders_count` Int32,
    `hd_part_time_delivered_orders_count` Int32,
    `hd_dcd_delivered_orders_count` Int32,
    `hd_delivered_orders_sales_value` Float32,
    `hd_trip_assigned_to_full_time_das` Int32,
    `hd_trip_assigned_to_part_time_das` Int32,
    `hd_trip_assigned_to_dcd` Int32,
    `created_ts` DateTime DEFAULT now(),
    `distinct_dpd` Int32,
    `hd_dpd_delivered_orders_count` Int32,
    `hd_trip_assigned_to_dpd` Int32
)
ENGINE = ReplacingMergeTree(created_ts)
PARTITION BY toYYYYMM(log_date)
PRIMARY KEY (log_date, fc_code)
ORDER BY (log_date, fc_code)
SETTINGS index_granularity = 8192;

-- silver.sz_da_rating (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_da_rating
(
    `id` String,
    `activity_date` Date,
    `da_id` String,
    `da_name` String,
    `fc_code` String,
    `rating_count` Int32,
    `rating_values` Float64,
    `updated_date` Date,
    `updated_time` String,
    `updated_ts` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(updated_ts)
PARTITION BY toYYYYMM(activity_date)
ORDER BY (fc_code, activity_date, da_id)
SETTINGS index_granularity = 8192;

-- silver.sz_delivery_exception_penalty (MergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_delivery_exception_penalty
(
    `fc_code` LowCardinality(String),
    `resource_type` LowCardinality(String),
    `fccode` LowCardinality(String),
    `ccnumber` String,
    `city` String,
    `createddate` Int32,
    `createdtime` Int32,
    `enterprisecode` String,
    `fcname` LowCardinality(String),
    `fctiming` String,
    `fctype` LowCardinality(String),
    `fctypes` Array(String),
    `isactive` String,
    `ispossibledelayactive` String,
    `iswithdadevicecontactno` String,
    `latitude` String,
    `longitude` String,
    `nightwindow` String,
    `nonworkinghour` Int32,
    `state` LowCardinality(String),
    `storeid` String,
    `updateddate` Int32,
    `updatedtime` Int32,
    `virtualreturnpupcode` String,
    `address` String,
    `created_ts` DateTime DEFAULT now(),
    `is_active` UInt8,
    `event_time` DateTime DEFAULT now()
)
ENGINE = MergeTree
PARTITION BY fccode
ORDER BY fccode
SETTINGS index_granularity = 8192;

-- silver.sz_driver (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_driver
(
    `driver_id` String,
    `mobile_no` Nullable(String),
    `city` Nullable(String),
    `created_by` Nullable(String),
    `created_ts` DateTime,
    `driving_licence_no` Nullable(String),
    `fc_codes` Array(String),
    `first_name` Nullable(String),
    `is_active` Nullable(String),
    `is_login_active` Nullable(String),
    `last_name` Nullable(String),
    `licence_expiry_date` Nullable(String),
    `login_id` Nullable(String),
    `status` Nullable(String),
    `transporter_name` Nullable(String),
    `updated_by` Nullable(String),
    `updated_ts` DateTime,
    `vehicle_id` Nullable(String),
    `event_ts` DateTime
)
ENGINE = ReplacingMergeTree(event_ts)
ORDER BY driver_id
SETTINGS index_granularity = 8192;

-- silver.sz_ecp_sto_pr_allocation_view_v1 (MergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_ecp_sto_pr_allocation_view_v1
(
    `batch_id` String,
    `created_by` String,
    `pr_creation_date` Date,
    `fccode` String,
    `pr_no` String,
    `article_id` String,
    `allocated_quantity` String,
    `article_description` String,
    `batch_no` String,
    `delivery_plant` String,
    `packed_quantity` String,
    `requested_quantity` String,
    `shipment_creation_date` Date,
    `shipment_id` String,
    `updated_date` Date,
    `updated_time` String,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(pr_creation_date)
ORDER BY pr_no
SETTINGS index_granularity = 8192;

-- silver.sz_employee (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_employee
(
    `batch_id` Nullable(String),
    `event_date` Date,
    `employee_id` String,
    `created_by` String,
    `created_ts` Nullable(DateTime),
    `updated_by` String,
    `updated_ts` DateTime64(3) DEFAULT now64(),
    `enterprise_id` Nullable(String),
    `ramco_id` Nullable(String),
    `joining_date` Nullable(Date),
    `full_name` String,
    `dob` Nullable(Date),
    `gender` LowCardinality(String),
    `fc_code` LowCardinality(String),
    `city` Nullable(String),
    `state` Nullable(String),
    `old_employee_id` Nullable(String),
    `sub_loc` Nullable(String),
    `job_type` Nullable(String),
    `role` Nullable(String),
    `last_working_date` Nullable(Date),
    `is_active` Int8 DEFAULT 0,
    `vendor` Nullable(String),
    `is_temporary_user` Int8 DEFAULT 0,
    `employee_user_id` Nullable(String),
    `email` Nullable(String),
    `enterprise_fc_code` Nullable(String),
    `enterprise_role` Nullable(String),
    `is_manually_created` Int8 DEFAULT 0,
    `profile_photo` Nullable(String),
    `contact_number` Nullable(String)
)
ENGINE = ReplacingMergeTree(event_date)
PARTITION BY toYYYYMM(event_date)
PRIMARY KEY employee_id
ORDER BY employee_id
SETTINGS index_granularity = 8192;

-- silver.sz_employee_badge (MergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_employee_badge
(
    `badge` LowCardinality(String),
    `badge_sequence` Int8,
    `badge_level` LowCardinality(String),
    `level_sequence` Int32,
    `min_days` Int32,
    `max_days` Int32,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = MergeTree
PRIMARY KEY (badge, badge_level)
ORDER BY (badge, badge_level)
SETTINGS index_granularity = 8192;

-- silver.sz_employee_badge_history (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_employee_badge_history
(
    `employee_id` String,
    `employee_user_id` String,
    `fc_code` LowCardinality(String),
    `event_type` LowCardinality(Nullable(String)),
    `event_date` DateTime,
    `old_badge` LowCardinality(Nullable(String)),
    `old_badge_level` LowCardinality(Nullable(String)),
    `current_badge` LowCardinality(Nullable(String)),
    `current_badge_level` LowCardinality(Nullable(String)),
    `current_badge_start_date` Nullable(Date),
    `current_badge_end_date` Nullable(Date),
    `next_badge` LowCardinality(Nullable(String)),
    `next_badge_level` LowCardinality(Nullable(String)),
    `tenure_days_completed` Int32,
    `leave_penalty_start_date` Nullable(Date),
    `leave_penalty_end_date` Nullable(Date),
    `leave_penalty_days` Int32,
    `loyalty_star_days` Int32,
    `loyalty_star_count` Int32,
    `on_penality` Int8,
    `locked_badge` LowCardinality(Nullable(String)),
    `locked_badge_level` LowCardinality(Nullable(String)),
    `locked_next_badge` Nullable(String),
    `locked_next_badge_level` Nullable(String),
    `locked_badge_date` Nullable(Date),
    `is_badge_locked` Int32,
    `unlocked_on` Nullable(Date),
    `created_ts` DateTime DEFAULT now(),
    `updated_ts` DateTime DEFAULT now(),
    `is_hr_override` UInt8,
    `is_badge_change` UInt8,
    `is_level_change` UInt8,
    `is_loyalty_star_change` UInt8,
    `current_badge_level_start_date` Nullable(Date),
    `current_badge_level_end_date` Nullable(Date)
)
ENGINE = ReplacingMergeTree(event_date)
PRIMARY KEY (event_date, employee_id)
ORDER BY (event_date, employee_id)
SETTINGS index_granularity = 8192;

-- silver.sz_employee_badge_history_temp (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_employee_badge_history_temp
(
    `employee_id` String,
    `employee_user_id` String,
    `fc_code` LowCardinality(String),
    `event_type` LowCardinality(Nullable(String)),
    `event_date` DateTime,
    `old_badge` LowCardinality(Nullable(String)),
    `old_badge_level` LowCardinality(Nullable(String)),
    `current_badge` LowCardinality(Nullable(String)),
    `current_badge_level` LowCardinality(Nullable(String)),
    `current_badge_start_date` Nullable(Date),
    `current_badge_end_date` Nullable(Date),
    `next_badge` LowCardinality(Nullable(String)),
    `next_badge_level` LowCardinality(Nullable(String)),
    `tenure_days_completed` Int32,
    `leave_penalty_start_date` Nullable(Date),
    `leave_penalty_end_date` Nullable(Date),
    `leave_penalty_days` Int32,
    `loyalty_star_days` Int32,
    `loyalty_star_count` Int32,
    `on_penality` Int8,
    `locked_badge` LowCardinality(Nullable(String)),
    `locked_badge_level` LowCardinality(Nullable(String)),
    `locked_next_badge` Nullable(String),
    `locked_next_badge_level` Nullable(String),
    `locked_badge_date` Nullable(Date),
    `is_badge_locked` Int32,
    `unlocked_on` Nullable(Date),
    `created_ts` DateTime DEFAULT now(),
    `updated_ts` DateTime DEFAULT now(),
    `is_hr_override` UInt8,
    `is_badge_change` UInt8,
    `is_level_change` UInt8,
    `is_loyalty_star_change` UInt8,
    `current_badge_level_start_date` Nullable(Date),
    `current_badge_level_end_date` Nullable(Date)
)
ENGINE = ReplacingMergeTree(event_date)
PRIMARY KEY (event_date, employee_id)
ORDER BY (event_date, employee_id)
SETTINGS index_granularity = 8192;

-- silver.sz_employee_badge_penalty_override (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_employee_badge_penalty_override
(
    `employee_id` String,
    `event_date` Date,
    `penalty_days_override` UInt64,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(created_ts)
ORDER BY (employee_id, event_date)
SETTINGS index_granularity = 8192;

-- silver.sz_employee_daily_attendance (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_employee_daily_attendance
(
    `batch_id` String,
    `created_ts` DateTime64(3),
    `created_by` String,
    `employee_id` String,
    `log_date` Date,
    `log_in_time` Nullable(DateTime) DEFAULT NULL,
    `log_out_time` Nullable(DateTime) DEFAULT NULL,
    `fc_code` String,
    `is_present` Int8 DEFAULT 0,
    `is_active` Int8 DEFAULT 0,
    `job_type` Nullable(String) DEFAULT NULL,
    `role` Nullable(String) DEFAULT NULL,
    `on_leave` Nullable(Int8) DEFAULT NULL,
    `leave_type` Nullable(String) DEFAULT NULL,
    `regularized_log_out` Nullable(DateTime) DEFAULT NULL,
    `regularized_log_in` Nullable(DateTime) DEFAULT NULL,
    `is_regularized` Int8 DEFAULT 0,
    `regularized_remarks` Nullable(String) DEFAULT NULL
)
ENGINE = ReplacingMergeTree(created_ts)
PARTITION BY toYYYYMM(log_date)
ORDER BY (employee_id, log_date)
SETTINGS index_granularity = 8192;

-- silver.sz_employee_profile_records (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_employee_profile_records
(
    `employee_user_id` String,
    `joining_date` Nullable(Date),
    `full_name` Nullable(String),
    `fc_code` String,
    `job_type` Nullable(String),
    `role` Nullable(String),
    `experience_status` String,
    `updated_date` Date,
    `current_badge` Nullable(String),
    `current_badge_level` Nullable(Int32),
    `tenure_days_completed` Nullable(Int32),
    `updated_ts` Nullable(Date),
    `reward_type` Nullable(String),
    `reward_timestamp` Nullable(Date),
    `reward` Nullable(String),
    `reward_data` Nullable(String),
    `reward_claim_date` Nullable(Date),
    `created_ts` Nullable(DateTime),
    `employee_id` String DEFAULT 'EMP0001'
)
ENGINE = ReplacingMergeTree(updated_date)
ORDER BY (employee_user_id, fc_code, experience_status)
SETTINGS index_granularity = 8192;

-- silver.sz_employee_profile_records_test (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_employee_profile_records_test
(
    `employee_user_id` String,
    `joining_date` Nullable(Date),
    `full_name` Nullable(String),
    `fc_code` String,
    `job_type` Nullable(String),
    `role` Nullable(String),
    `experience_status` String,
    `updated_date` Date,
    `created_ts` DateTime DEFAULT now(),
    `employee_id` Nullable(String)
)
ENGINE = ReplacingMergeTree(updated_date)
ORDER BY (employee_user_id, fc_code, experience_status)
SETTINGS index_granularity = 8192;

-- silver.sz_employee_profile_recrods_temp (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_employee_profile_recrods_temp
(
    `employee_user_id` String,
    `joining_date` Nullable(Date),
    `full_name` Nullable(String),
    `fc_code` String,
    `job_type` Nullable(String),
    `role` Nullable(String),
    `experience_status` String,
    `updated_date` Date,
    `current_badge` Nullable(String),
    `current_badge_level` Nullable(Int32),
    `tenure_days_completed` Nullable(Int32),
    `updated_ts` Nullable(Date),
    `reward_type` Nullable(String),
    `reward_timestamp` Nullable(Date),
    `reward` Nullable(String),
    `reward_data` Nullable(String),
    `reward_claim_date` Nullable(Date),
    `created_ts` Nullable(DateTime),
    `employee_id` String DEFAULT 'EMP001'
)
ENGINE = ReplacingMergeTree(updated_date)
ORDER BY (employee_user_id, fc_code, experience_status)
SETTINGS index_granularity = 8192;

-- silver.sz_employee_rewards (MergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_employee_rewards
(
    `employee_id` String,
    `employee_user_id` String,
    `fc_code` String,
    `reward_type` LowCardinality(String),
    `reward_timestamp` DateTime,
    `reward` LowCardinality(String),
    `reward_data` String,
    `reward_id` String,
    `reward_claim_date` Date,
    `created_ts` DateTime DEFAULT now(),
    `badge` Nullable(String)
)
ENGINE = MergeTree
PRIMARY KEY (fc_code, employee_id)
ORDER BY (fc_code, employee_id)
SETTINGS index_granularity = 8192;

-- silver.sz_employee_rewards_temp (MergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_employee_rewards_temp
(
    `employee_id` String,
    `employee_user_id` String,
    `fc_code` String,
    `reward_type` LowCardinality(String),
    `reward_timestamp` DateTime,
    `reward` LowCardinality(String),
    `reward_data` String,
    `reward_id` String,
    `reward_claim_date` Date,
    `created_ts` DateTime DEFAULT now(),
    `badge` Nullable(String)
)
ENGINE = MergeTree
PRIMARY KEY (fc_code, employee_id)
ORDER BY (fc_code, employee_id)
SETTINGS index_granularity = 8192;

-- silver.sz_employee_roster (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_employee_roster
(
    `event_date` Date,
    `log_date` Date,
    `employee_id` String,
    `shift_code` Nullable(String),
    `shift_start_time` Nullable(DateTime),
    `shift_end_time` Nullable(DateTime),
    `is_night_shift` Int8,
    `employee_roster_status` String,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(event_date)
PRIMARY KEY (log_date, employee_id)
ORDER BY (log_date, employee_id)
SETTINGS index_granularity = 8192;

-- silver.sz_employee_shift (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_employee_shift
(
    `batch_id` String,
    `created_by` String,
    `event_date` Date,
    `shift_code` LowCardinality(String),
    `start_time` String,
    `end_time` String,
    `is_night_shift` Int8,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(event_date)
PRIMARY KEY shift_code
ORDER BY shift_code
SETTINGS index_granularity = 8192;

-- silver.sz_employee_temp (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_employee_temp
(
    `batch_id` Nullable(String),
    `event_date` Date,
    `employee_id` String,
    `created_by` String,
    `created_ts` Nullable(DateTime),
    `updated_by` String,
    `updated_ts` DateTime64(3) DEFAULT now64(),
    `enterprise_id` Nullable(String),
    `ramco_id` Nullable(String),
    `joining_date` Nullable(Date),
    `full_name` String,
    `dob` Date,
    `gender` LowCardinality(String),
    `fc_code` LowCardinality(String),
    `city` Nullable(String),
    `state` Nullable(String),
    `old_employee_id` Nullable(String),
    `sub_loc` Nullable(String),
    `job_type` Nullable(String),
    `role` Nullable(String),
    `last_working_date` Nullable(Date),
    `is_active` Int8 DEFAULT 0,
    `vendor` Nullable(String),
    `is_temporary_user` Int8 DEFAULT 0,
    `loginid` Nullable(String),
    `email` Nullable(String),
    `enterprise_fc_code` Nullable(String),
    `enterprise_role` Nullable(String),
    `is_manually_created` Int8 DEFAULT 0,
    `employee_user_id` String,
    `profile_photo` String,
    `badge` String,
    `contact_number` String
)
ENGINE = ReplacingMergeTree(event_date)
PARTITION BY toYYYYMM(event_date)
PRIMARY KEY employee_id
ORDER BY employee_id
SETTINGS index_granularity = 8192;

-- silver.sz_fc_mapping (MergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_fc_mapping
(
    `fc_code` String,
    `first_fc` String,
    `jit_code` String,
    `description` String,
    `location` String,
    `city` String,
    `type` String,
    `city_type` String
)
ENGINE = MergeTree
ORDER BY fc_code
SETTINGS index_granularity = 8192;

-- silver.sz_fc_master (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_fc_master
(
    `fc_code` String,
    `cc_number` Nullable(String),
    `city` Nullable(String),
    `created_ts` DateTime,
    `enterprise_code` Nullable(String),
    `fc_name` String,
    `fc_timing` Nullable(String),
    `fc_type` Nullable(String),
    `fc_types` Array(String),
    `is_active` Nullable(String),
    `is_possible_delay_active` Nullable(String),
    `is_with_da_device_contact_no` Nullable(String),
    `latitude` Nullable(String),
    `longitude` Nullable(String),
    `night_window` Nullable(String),
    `non_working_hour` Int32,
    `state` Nullable(String),
    `store_id` Nullable(String),
    `updated_ts` DateTime,
    `virtual_return_pup_code` Nullable(String),
    `address` Nullable(String),
    `pwp_multi_shipment_threshold` String DEFAULT '2',
    `cluster_id` String,
    `app_cc_number` String DEFAULT 'Web',
    `max_km_limit1` Int32 DEFAULT 0,
    `max_km_limit2` Int32 DEFAULT 0,
    `event_time` DateTime,
    `fc_tenure` String DEFAULT 'New'
)
ENGINE = ReplacingMergeTree(event_time)
ORDER BY fc_code
SETTINGS index_granularity = 8192;

-- silver.sz_fc_master_01 (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_fc_master_01
(
    `fc_code` String,
    `cc_number` Nullable(String),
    `city` Nullable(String),
    `created_ts` DateTime,
    `enterprise_code` Nullable(String),
    `fc_name` String,
    `fc_timing` Nullable(String),
    `fc_type` Nullable(String),
    `fc_types` Array(String),
    `is_active` Nullable(String),
    `is_possible_delay_active` Nullable(String),
    `is_with_da_device_contact_no` Nullable(String),
    `latitude` Nullable(String),
    `longitude` Nullable(String),
    `night_window` Nullable(String),
    `non_working_hour` Int32,
    `state` Nullable(String),
    `store_id` Nullable(String),
    `updated_ts` DateTime,
    `virtual_return_pup_code` Nullable(String),
    `address` Nullable(String),
    `pwp_multi_shipment_threshold` String DEFAULT '2',
    `cluster_id` String,
    `app_cc_number` String DEFAULT 'Web',
    `max_km_limit1` Int32 DEFAULT 0,
    `max_km_limit2` Int32 DEFAULT 0,
    `event_time` DateTime,
    `fc_tenure` String DEFAULT 'New'
)
ENGINE = ReplacingMergeTree(event_time)
ORDER BY (fc_code, fc_tenure)
SETTINGS index_granularity = 8192;

-- silver.sz_fc_master_da (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_fc_master_da
(
    `fc_code` LowCardinality(String),
    `city` LowCardinality(Nullable(String)),
    `created_ts` DateTime,
    `fc_name` LowCardinality(String),
    `is_active` Nullable(String),
    `updated_date` Date,
    `updated_ts` DateTime,
    `event_time` DateTime,
    `fc_tenure` LowCardinality(String) DEFAULT 'New'
)
ENGINE = ReplacingMergeTree(event_time)
ORDER BY (fc_code, fc_tenure)
SETTINGS index_granularity = 8192;

-- silver.sz_fc_master_temp (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_fc_master_temp
(
    `fc_code` String,
    `cc_number` Nullable(String),
    `city` Nullable(String),
    `created_ts` DateTime,
    `enterprise_code` Nullable(String),
    `fc_name` String,
    `fc_timing` Nullable(String),
    `fc_type` Nullable(String),
    `fc_types` Array(String),
    `is_active` Nullable(String),
    `is_possible_delay_active` Nullable(String),
    `is_with_da_device_contact_no` Nullable(String),
    `latitude` Nullable(String),
    `longitude` Nullable(String),
    `night_window` Nullable(String),
    `non_working_hour` Int32,
    `state` Nullable(String),
    `store_id` Nullable(String),
    `updated_ts` DateTime,
    `virtual_return_pup_code` Nullable(String),
    `address` Nullable(String),
    `pwp_multi_shipment_threshold` String DEFAULT '2',
    `cluster_id` String,
    `app_cc_number` String DEFAULT 'Web',
    `max_km_limit1` Int32 DEFAULT 0,
    `max_km_limit2` Int32 DEFAULT 0,
    `event_time` DateTime,
    `fc_tenure` String DEFAULT 'New'
)
ENGINE = ReplacingMergeTree(event_time)
ORDER BY (fc_code, fc_tenure, fc_name)
SETTINGS index_granularity = 8192;

-- silver.sz_fc_master_test (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_fc_master_test
(
    `fc_code` String,
    `cc_number` Nullable(String),
    `city` Nullable(String),
    `created_ts` Nullable(DateTime),
    `enterprise_code` Nullable(String),
    `fc_name` Nullable(String),
    `fc_timing` Nullable(String),
    `fc_type` Nullable(String),
    `fc_types` Array(String),
    `is_active` Nullable(String),
    `is_possible_delay_active` Nullable(String),
    `is_with_da_device_contact_no` Nullable(String),
    `latitude` Nullable(String),
    `longitude` Nullable(String),
    `night_window` Nullable(String),
    `non_working_hour` Nullable(Int32),
    `state` Nullable(String),
    `store_id` Nullable(String),
    `updated_ts` Nullable(DateTime),
    `virtual_return_pup_code` Nullable(String),
    `address` Nullable(String),
    `pwp_multi_shipment_threshold` String DEFAULT '2',
    `cluster_id` Nullable(String),
    `app_cc_number` String DEFAULT 'Web',
    `max_km_limit1` Int32 DEFAULT 0,
    `max_km_limit2` Int32 DEFAULT 0,
    `event_time` DateTime
)
ENGINE = ReplacingMergeTree(event_time)
ORDER BY fc_code
SETTINGS index_granularity = 8192;

-- silver.sz_fc_productivity (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_fc_productivity
(
    `fc_code` LowCardinality(String),
    `fc_name` LowCardinality(String),
    `log_date` Date,
    `delivered_shipments_volume` Int32,
    `delivered_shipments_value` Float32,
    `hd_delivered_shipments_volume` Int32,
    `hd_delivered_shipments_value` Float32,
    `pup_delivered_shipments_volume` Int32,
    `pup_delivered_shipments_value` Float32,
    `hd_on_time_delivered_shipments` Int32,
    `hd_late_shipments` Int32,
    `hd_set_capacity` Int32,
    `hd_consumed_capacity` Int32,
    `hd_open_shipments_percentage` Nullable(Float32),
    `hd_total_slots` Int32,
    `hd_adj_ds` Nullable(Int32),
    `hd_adj_ds_cds` Nullable(Int32),
    `pup_set_capacity` Int32,
    `pup_consumed_capacity` Int32,
    `pup_on_time` Int32,
    `total_pup_orders_count` Int32,
    `total_hd_orders_count` Int32,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(created_ts)
PARTITION BY toYYYYMM(log_date)
PRIMARY KEY (log_date, fc_code)
ORDER BY (log_date, fc_code)
SETTINGS index_granularity = 8192;

-- silver.sz_fc_tenure_config (MergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_fc_tenure_config
(
    `config_name` LowCardinality(String),
    `cycle_threshold` UInt8 DEFAULT 4,
    `event_time` DateTime('Asia/Kolkata') DEFAULT now('Asia/Kolkata')
)
ENGINE = MergeTree
ORDER BY config_name
SETTINGS index_granularity = 8192;

-- silver.sz_fcmaster (MergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_fcmaster
(
    `batch_id` String,
    `created_by` String,
    `fc_code` String,
    `ccnumber` String,
    `city` String,
    `createddate` Int32,
    `createdtime` Int32,
    `enterprisecode` String,
    `fcname` String,
    `fctiming` String,
    `fctype` String,
    `fctypes` Array(String),
    `isactive` String,
    `ispossibledelayactive` String,
    `iswithdadevicecontactno` String,
    `latitude` String,
    `longitude` String,
    `nightwindow` String,
    `nonworkinghour` Int32,
    `state` String,
    `storeid` String,
    `updateddate` Int32,
    `updatedtime` Int32,
    `virtualreturnpupcode` String,
    `address` String,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = MergeTree
ORDER BY fc_code
SETTINGS index_granularity = 8192;

-- silver.sz_fcmaster_local (MergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_fcmaster_local
(
    `batch_id` String,
    `created_by` String,
    `fccode` String,
    `ccnumber` String,
    `city` String,
    `createddate` Int32,
    `createdtime` Int32,
    `enterprisecode` String,
    `fcname` String,
    `fctiming` String,
    `fctype` String,
    `fctypes` Array(String),
    `isactive` String,
    `ispossibledelayactive` String,
    `iswithdadevicecontactno` String,
    `latitude` String,
    `longitude` String,
    `nightwindow` String,
    `nonworkinghour` Int32,
    `state` String,
    `storeid` String,
    `updateddate` Int32,
    `updatedtime` Int32,
    `virtualreturnpupcode` String,
    `address` String,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = MergeTree
ORDER BY fccode
SETTINGS index_granularity = 8192;

-- silver.sz_fcscorecardview (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_fcscorecardview
(
    `batch_id` String,
    `created_by` String,
    `id` String,
    `activitydate` String,
    `fccode` String,
    `fcname` Nullable(String),
    `updateddate` Nullable(String),
    `updatedtime` Nullable(String),
    `bookedordersdetails_bookedOrdersCount` Nullable(Float64),
    `bookedordersdetails_hdBookedOrdersCount` Nullable(Float64),
    `bookedordersdetails_pupBookedOrdersCount` Nullable(Float64),
    `bookedordersdetails_totalPups` Nullable(Float64),
    `bookedordersdetails_totalPincodes` Nullable(Float64),
    `bookedordersdetails_bookedOrdersSalesValue` Nullable(Float64),
    `bookedordersdetails_hdBookedOrdersSalesValue` Nullable(Float64),
    `bookedordersdetails_pupBookedOrdersSalesValue` Nullable(Float64),
    `bookedordersdetails_livePincodesCount` Nullable(Float64),
    `bookedordersdetails_livePupsCount` Nullable(Float64),
    `csatratingdetails_customerFeedbacks` Nullable(Float64),
    `csatratingdetails_customerFeedbacksWithRating` Nullable(Float64),
    `csatratingdetails_customerFeedbacksWithRatingAndComments` Nullable(Float64),
    `csatratingdetails_csatRatingValues` Nullable(Float64),
    `csatratingdetails_csatRatingValuesWithComments` Nullable(Float64),
    `daproductivitydetails_distinctDas` Nullable(Float64),
    `daproductivitydetails_distinctFullTimeDas` Nullable(Float64),
    `daproductivitydetails_distinctPartTimeDas` Nullable(Float64),
    `daproductivitydetails_distinctDCDDas` Nullable(Float64),
    `daproductivitydetails_distinctDPDDas` Nullable(Float64),
    `daproductivitydetails_hdDeliveredOrdersCount` Nullable(Float64),
    `daproductivitydetails_hdFullTimeDeliveredOrdersCount` Nullable(Float64),
    `daproductivitydetails_hdPartTimeDeliveredOrdersCount` Nullable(Float64),
    `daproductivitydetails_hdDCDDeliveredOrdersCount` Nullable(Float64),
    `daproductivitydetails_hdDPDDeliveredOrdersCount` Nullable(Float64),
    `daproductivitydetails_hdDeliveredOrdersSalesValue` Nullable(Float64),
    `daproductivitydetails_hdTripAssignedToFullTimeDas` Nullable(Float64),
    `daproductivitydetails_hdTripAssignedToPartTimeDas` Nullable(Float64),
    `daproductivitydetails_hdTripAssignedToDCD` Nullable(Float64),
    `daproductivitydetails_hdTripAssignedToDPD` Nullable(Float64),
    `deliveredshipmentsdetails_deliveredShipmentsVolumn` Nullable(Float64),
    `deliveredshipmentsdetails_deliveredShipmentsValue` Nullable(Float64),
    `deliveredshipmentsdetails_hdDeliveredShipmentsVolumn` Nullable(Float64),
    `deliveredshipmentsdetails_hdDeliveredShipmentsValue` Nullable(Float64),
    `deliveredshipmentsdetails_pupDeliveredShipmentsVolumn` Nullable(Float64),
    `deliveredshipmentsdetails_pupDeliveredShipmentsValue` Nullable(Float64),
    `deliveredshipmentsdetails_hdCDSDeliveredShipmentsVolumn` Nullable(Float64),
    `deliveredshipmentsdetails_hdregularDeliveredShipmentsVolumn` Nullable(Float64),
    `deliveredshipmentsdetails_adjustedHdShipmentMin` Nullable(Float64),
    `deliveredshipmentsdetails_adjustedCDSHdShipmentMin` Nullable(Float64),
    `deliveredshipmentsdetails_hdOntimeDeliveredShipments` Nullable(Float64),
    `deliveredshipmentsdetails_hdLateShipments` Nullable(Float64),
    `deliveredshipmentsdetails_pupOnTimeShipment` Nullable(Float64),
    `deliveredshipmentsdetails_hdSetCapacity` Nullable(Float64),
    `deliveredshipmentsdetails_hdConsumedCapacity` Nullable(Float64),
    `deliveredshipmentsdetails_pupSetCapacity` Nullable(Float64),
    `deliveredshipmentsdetails_pupConsumedCapacity` Nullable(Float64),
    `deliveredshipmentsdetails_hdOpenShipmentsPercentage` Nullable(String),
    `deliveredshipmentsdetails_hdTotalSlots` Nullable(Float64),
    `deliveredshipmentsdetails_hdAdjDs` Nullable(String),
    `deliveredshipmentsdetails_hdAdjDsCds` Nullable(String),
    `deliveredshipmentsdetails_totalPupOrdersCount` Nullable(Float64),
    `deliveredshipmentsdetails_totalHdOrdersCount` Nullable(Float64),
    `deliveryspeeddetails_hdShipmentsCount` Nullable(Float64),
    `deliveryspeeddetails_pupShipmentsCount` Nullable(Float64),
    `deliveryspeeddetails_hdShipmentsDeliveredTimeInMin` Nullable(Float64),
    `deliveryspeeddetails_hdAdjustedShipmentsDeliveredTimeInMin` Nullable(Float64),
    `deliveryspeeddetails_pupShipmentsDeliveredTimeInMin` Nullable(Float64),
    `deliveryspeeddetails_pupAdjustedShipmentsDeliveredTimeInMin` Nullable(Float64),
    `deliveryspeeddetails_cdsHdShipmentsDeliveredTimeInMin` Nullable(Float64),
    `deliveryspeeddetails_cdsHdAdjustedShipmentsDeliveredTimeInMin` Nullable(Float64),
    `deliveryspeeddetails_cdsPupShipmentsDeliveredTimeInMin` Nullable(Float64),
    `deliveryspeeddetails_cdsPupAdjustedShipmentsDeliveredTimeInMin` Nullable(Float64),
    `deliveryspeeddetails_boHdShipmentsDeliveredTimeInMin` Nullable(Float64),
    `deliveryspeeddetails_boHdAdjustedShipmentsDeliveredTimeInMin` Nullable(Float64),
    `deliveryspeeddetails_boPupShipmentsDeliveredTimeInMin` Nullable(Float64),
    `deliveryspeeddetails_boPupAdjustedShipmentsDeliveredTimeInMin` Nullable(Float64),
    `deliveryspeeddetails_cdsHdShipmentsCount` Nullable(Float64),
    `deliveryspeeddetails_cdsPupShipmentsCount` Nullable(Float64),
    `deliveryspeeddetails_boHdShipmentsCount` Nullable(Float64),
    `deliveryspeeddetails_boPupShipmentsCount` Nullable(Float64),
    `hdattemptedordersdetails_reAttemptedOrdersCount` Nullable(Float64),
    `hdattemptedordersdetails_totalDeliveredOrdersCount` Nullable(Float64),
    `infullmissesordersdetails_shortOrdersCount` Nullable(Float64),
    `infullmissesordersdetails_waveShortOrdersCount` Nullable(Float64),
    `infullmissesordersdetails_pickShortOrdersCount` Nullable(Float64),
    `infullmissesordersdetails_itemMissingOrdersCount` Nullable(Float64),
    `infullmissesordersdetails_itemDamagedOrdersCount` Nullable(Float64),
    `infullmissesordersdetails_shortOrdersSalesValue` Nullable(Float64),
    `infullmissesordersdetails_itemMissingOrdersSalesValue` Nullable(Float64),
    `infullmissesordersdetails_itemDamagedOrdersSalesValue` Nullable(Float64),
    `infullmissesordersdetails_totalDeliveredOrdersCount` Nullable(Float64),
    `multipickordersdetails_multiPickedDepositedOrdersCount` Nullable(Float64),
    `multipickordersdetails_totalDepositedOrdersCount` Nullable(Float64),
    `ontimeordersdetails_hdOnTimeOrdersCount` Nullable(Float64),
    `ontimeordersdetails_pupOnTimeOrdersCount` Nullable(Float64),
    `ontimeordersdetails_totalPupOrdersCount` Nullable(Float64),
    `ontimeordersdetails_totalHdOrdersCount` Nullable(Float64),
    `ontimeordersdetails_totalHdOrdersCountIncludingAttempts` Nullable(Float64),
    `ontimeordersdetails_hdLateShipmentCount` Nullable(Float64),
    `openshipmentsdetails_openPastShipments` Nullable(Float64),
    `openshipmentsdetails_overallOpenPastShipments` Nullable(Float64),
    `openshipmentsdetails_pastShipmentsDelivered` Nullable(Float64),
    `openshipmentsdetails_shipmentsToBeDeliveredForSlotDateT` Nullable(Float64),
    `openshipmentsdetails_hdShipmentsDeliveredForSlotDateT` Nullable(Float64),
    `openshipmentsdetails_hdShipmentsToBeDeliveredForSlotDateT` Nullable(Float64),
    `openshipmentsdetails_hdFulfillmentRate` Nullable(String),
    `openshipmentsdetails_hdShipmentsDeliveredOnTimeForSlotDateT` Nullable(Float64),
    `openshipmentsdetails_hdOnTimePercentage` Nullable(String),
    `openshipmentsdetails_hdShipmentsToBeDeliveredForSlotDateTExcludeAttempts` Nullable(Float64),
    `openshipmentsdetails_hdOnTimeOnlyDeliveredShipmentsPercentage` Nullable(String),
    `openshipmentsdetails_attemptedShipments` Nullable(Float64),
    `openshipmentsdetails_shipmentsPendingToDeliver` Nullable(Float64),
    `qcactivitydetails_qcedOrders` Nullable(Float64),
    `qcactivitydetails_depositedOrders` Nullable(Float64),
    `shopperproductivitydetails_distinctShoppers` Nullable(Float64),
    `shopperproductivitydetails_distinctFullTimeShoppers` Nullable(Float64),
    `shopperproductivitydetails_distinctPartTimeShoppers` Nullable(Float64),
    `shopperproductivitydetails_distinctRegularPickShoppers` Nullable(Float64),
    `shopperproductivitydetails_distinctRegularPickFullTimeShoppers` Nullable(Float64),
    `shopperproductivitydetails_distinctRegularPickPartTimeShoppers` Nullable(Float64),
    `shopperproductivitydetails_distinctGroupPickShoppers` Nullable(Float64),
    `shopperproductivitydetails_regularPickPackedCount` Nullable(Float64),
    `shopperproductivitydetails_groupPickPackedCount` Nullable(Float64),
    `shopperproductivitydetails_itemsPackedCount` Nullable(Float64),
    `shopperproductivitydetails_itemsQtyPackedCount` Nullable(Float64),
    `shopperproductivitydetails_totalPwpCycleTime` Nullable(String),
    `shopperproductivitydetails_depositedOrdersCount` Nullable(Float64),
    `shopperproductivitydetails_depositedOrdersSalesValue` Nullable(String),
    `shopperproductivitydetails_itemsPackedCountFullTime` Nullable(Float64),
    `shopperproductivitydetails_itemsPackedCountPartTime` Nullable(Float64),
    `shopperproductivitydetails_itemsQtyPackedCountFullTime` Nullable(Float64),
    `shopperproductivitydetails_itemsQtyPackedCountPartTime` Nullable(Float64),
    `shortcratedetails_pupReceivingShortCratesCount` Nullable(Float64),
    `shortcratedetails_cratesShortLoadedCount` Nullable(Float64),
    `shortcratedetails_totalCratesLoadedCount` Nullable(Float64),
    `tripmetricdetails_distinctVehicles` Nullable(Float64),
    `tripmetricdetails_hdTripsCount` Nullable(Float64),
    `tripmetricdetails_pupTripsCount` Nullable(Float64),
    `tripmetricdetails_multiChannelTripsCount` Nullable(Float64),
    `tripmetricdetails_hdOrdersCount` Nullable(Float64),
    `tripmetricdetails_pupOrdersCount` Nullable(Float64),
    `tripmetricdetails_multiChannelOrdersCount` Nullable(Float64),
    `tripmetricdetails_ordersPlannedCount` Nullable(Float64),
    `tripmetricdetails_vehicleMapped` Nullable(Float64),
    `tripmetricdetails_vehiclesReported` Nullable(Float64),
    `vehicleandassetmappingcompliancedetails_vehicleMappedTripsCount` Nullable(Float64),
    `vehicleandassetmappingcompliancedetails_daDeviceMappedTripsCount` Nullable(Float64),
    `vehicleandassetmappingcompliancedetails_daDeviceMappedAELCount` Nullable(Float64),
    `vehicleandassetmappingcompliancedetails_daDeviceMappedBYODCount` Nullable(Float64),
    `vehicleandassetmappingcompliancedetails_totalTripsCount` Nullable(Float64),
    `vehicleandassetmappingcompliancedetails_totalHdTripsCount` Nullable(Float64),
    `returnshipmentdetails` Nullable(String),
    `paymentmethoddetails` Nullable(String),
    `paymenttypedetails` Nullable(String),
    `vehicleutilizationdetails` Nullable(String),
    `slotperformancesdetails` Nullable(String),
    `created_ts` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree
ORDER BY (batch_id, fccode, activitydate)
SETTINGS index_granularity = 8192;

-- silver.sz_fcscorecardview_v2 (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_fcscorecardview_v2
(
    `batch_id` String,
    `created_by` String,
    `id` String,
    `activity_date` Nullable(Date),
    `fc_code` LowCardinality(String),
    `fc_name` String,
    `booked_orders_details` Nullable(String),
    `consumption_slot_details` Nullable(String),
    `csat_rating_details` Nullable(String),
    `da_productivity_details` Nullable(String),
    `delivered_shipments_details` Nullable(String),
    `delivery_speed_details` Nullable(String),
    `hd_attempted_orders_details` Nullable(String),
    `in_full_misses_orders_details` Nullable(String),
    `loading_scan_compliance_details` Nullable(String),
    `multi_pick_orders_details` Nullable(String),
    `on_time_orders_details` Nullable(String),
    `open_shipments_details` Nullable(String),
    `overall_slot_capacity_details` Nullable(String),
    `payment_method_details` Nullable(String),
    `payment_type_details` Nullable(String),
    `qc_activity_details` Nullable(String),
    `return_shipment_details` Nullable(String),
    `shopper_productivity_details` Nullable(String),
    `short_crate_details` Nullable(String),
    `slot_details` Nullable(String),
    `slot_performances_details` Nullable(String),
    `trip_metric_details` Nullable(String),
    `vehicle_and_asset_mapping_compliance_details` Nullable(String),
    `vehicle_utilization_details` Nullable(String),
    `updated_date` Nullable(Date),
    `updated_time` Nullable(String),
    `created_ts` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree
PARTITION BY toYYYYMM(created_ts)
ORDER BY (fc_code, id)
SETTINGS index_granularity = 8192;

-- silver.sz_global_configs (MergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_global_configs
(
    `config` String,
    `value` Float32,
    `extra` String,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = MergeTree
PRIMARY KEY config
ORDER BY config
SETTINGS index_granularity = 8192;

-- silver.sz_incentive_period (MergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_incentive_period
(
    `incentive_cycle` Int8,
    `start_date` Date,
    `end_date` Date,
    `fc_code` String,
    `year` String,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = MergeTree
PRIMARY KEY (year, incentive_cycle)
ORDER BY (year, incentive_cycle)
SETTINGS index_granularity = 8192;

-- silver.sz_items (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_items
(
    `id` String,
    `back_end_note_text` Nullable(String),
    `back_end_offer_text` Nullable(String),
    `cess_perc` Nullable(String),
    `cgst_perc` Nullable(String),
    `crate_id` LowCardinality(Nullable(String)),
    `box_id` Nullable(String),
    `created_ts` DateTime,
    `dc_cess_perc` Nullable(String),
    `dc_cgst_perc` Nullable(String),
    `dc_igst_perc` Nullable(String),
    `dc_sgst_perc` Nullable(String),
    `discount` Nullable(Float64),
    `ean` LowCardinality(Nullable(String)),
    `fc_code` LowCardinality(String),
    `free_article` Nullable(String),
    `igst_perc` Nullable(String),
    `item_attribute` Nullable(String),
    `item_category` Nullable(String),
    `item_id` LowCardinality(Nullable(String)),
    `item_name` LowCardinality(Nullable(String)),
    `item_original_qty` Nullable(Int32),
    `item_qty` Nullable(Int32),
    `item_shorted` Nullable(Int32),
    `item_split_across_crates` Nullable(String),
    `item_type` LowCardinality(Nullable(String)),
    `item_weight` Nullable(String),
    `manufacture_date` Nullable(Date),
    `mrp_batch` Nullable(String),
    `offer_text` Nullable(String),
    `order_type` LowCardinality(Nullable(String)),
    `prime_line_no` Nullable(String),
    `return_order_id` Nullable(String),
    `return_qty` Nullable(String),
    `return_reason` LowCardinality(Nullable(String)),
    `return_reason_code` LowCardinality(Nullable(String)),
    `safety_factor_qty` Nullable(String),
    `sales_order_id` String,
    `selling_price` Nullable(String),
    `sgst_perc` Nullable(String),
    `ship_by_date` Nullable(Date),
    `shipment_id` Nullable(String),
    `short_type` Nullable(String),
    `so_shipment_line_key` Nullable(String),
    `t_image_path` Nullable(String),
    `unit_selling_base_price` Nullable(String),
    `updated_ts` DateTime,
    `z_image_path` Nullable(String),
    `event_time` DateTime
)
ENGINE = ReplacingMergeTree(event_time)
PARTITION BY toYYYYMM(created_ts)
ORDER BY (fc_code, sales_order_id, id)
SETTINGS index_granularity = 8192;

-- silver.sz_items_temp (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_items_temp
(
    `id` String,
    `back_end_note_text` Nullable(String),
    `back_end_offer_text` Nullable(String),
    `cess_perc` Nullable(String),
    `cgst_perc` Nullable(String),
    `crate_id` Nullable(String),
    `box_id` Nullable(String),
    `created_ts` DateTime,
    `dc_cess_perc` Nullable(String),
    `dc_cgst_perc` Nullable(String),
    `dc_igst_perc` Nullable(String),
    `dc_sgst_perc` Nullable(String),
    `discount` Nullable(Float64),
    `ean` Nullable(String),
    `fc_code` String,
    `free_article` Nullable(String),
    `igst_perc` Nullable(String),
    `item_attribute` Nullable(String),
    `item_category` Nullable(String),
    `item_id` Nullable(String),
    `item_name` Nullable(String),
    `item_original_qty` Nullable(Int32),
    `item_qty` Nullable(Int32),
    `item_shorted` Nullable(Int32),
    `item_split_across_crates` Nullable(String),
    `item_type` Nullable(String),
    `item_weight` Nullable(String),
    `manufacture_date` Nullable(Date),
    `mrp_batch` Nullable(String),
    `offer_text` Nullable(String),
    `order_type` Nullable(String),
    `prime_line_no` Nullable(String),
    `return_order_id` Nullable(String),
    `return_qty` Nullable(String),
    `return_reason` Nullable(String),
    `return_reason_code` Nullable(String),
    `safety_factor_qty` Nullable(String),
    `sales_order_id` String,
    `selling_price` Nullable(String),
    `sgst_perc` Nullable(String),
    `ship_by_date` Nullable(Date),
    `shipment_id` Nullable(String),
    `short_type` Nullable(String),
    `so_shipment_line_key` Nullable(String),
    `t_image_path` Nullable(String),
    `unit_selling_base_price` Nullable(String),
    `updated_ts` DateTime,
    `z_image_path` Nullable(String),
    `event_time` DateTime
)
ENGINE = ReplacingMergeTree(updated_ts)
PARTITION BY toYYYYMM(created_ts)
ORDER BY (fc_code, sales_order_id, id)
SETTINGS index_granularity = 8192;

-- silver.sz_items_test (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_items_test
(
    `id` String,
    `back_end_note_text` Nullable(String),
    `back_end_offer_text` Nullable(String),
    `cess_perc` Nullable(String),
    `cgst_perc` Nullable(String),
    `crate_id` LowCardinality(Nullable(String)),
    `box_id` Nullable(String),
    `created_ts` DateTime,
    `dc_cess_perc` Nullable(String),
    `dc_cgst_perc` Nullable(String),
    `dc_igst_perc` Nullable(String),
    `dc_sgst_perc` Nullable(String),
    `discount` Nullable(Float64),
    `ean` LowCardinality(Nullable(String)),
    `fc_code` LowCardinality(String),
    `free_article` Nullable(String),
    `igst_perc` Nullable(String),
    `item_attribute` Nullable(String),
    `item_category` Nullable(String),
    `item_id` LowCardinality(Nullable(String)),
    `item_name` LowCardinality(Nullable(String)),
    `item_original_qty` Nullable(Int32),
    `item_qty` Nullable(Int32),
    `item_shorted` Nullable(Int32),
    `item_split_across_crates` Nullable(String),
    `item_type` LowCardinality(Nullable(String)),
    `item_weight` Nullable(String),
    `manufacture_date` Nullable(Date),
    `mrp_batch` Nullable(String),
    `offer_text` Nullable(String),
    `order_type` LowCardinality(Nullable(String)),
    `prime_line_no` Nullable(String),
    `return_order_id` Nullable(String),
    `return_qty` Nullable(String),
    `return_reason` LowCardinality(Nullable(String)),
    `return_reason_code` LowCardinality(Nullable(String)),
    `safety_factor_qty` Nullable(String),
    `sales_order_id` String,
    `selling_price` Nullable(String),
    `sgst_perc` Nullable(String),
    `ship_by_date` Nullable(Date),
    `shipment_id` Nullable(String),
    `short_type` Nullable(String),
    `so_shipment_line_key` Nullable(String),
    `t_image_path` Nullable(String),
    `unit_selling_base_price` Nullable(String),
    `updated_ts` DateTime,
    `z_image_path` Nullable(String),
    `event_time` DateTime
)
ENGINE = ReplacingMergeTree(event_time)
PARTITION BY toYYYYMM(created_ts)
ORDER BY (fc_code, sales_order_id, id)
SETTINGS index_granularity = 8192;

-- silver.sz_itemsraw (MergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_itemsraw
(
    `batch_id` String,
    `created_by` String,
    `id` String,
    `backendnotetext` String,
    `backendoffertext` String,
    `cessperc` String,
    `cgstperc` String,
    `crateid` String,
    `boxid` String,
    `createddate` Nullable(Date),
    `createdtime` String,
    `dccessperc` String,
    `dccgstperc` String,
    `dcigstperc` String,
    `dcsgstperc` String,
    `discount` Nullable(Float64),
    `ean` String,
    `fccode` String,
    `freearticle` String,
    `igstperc` String,
    `itemattribute` String,
    `itemcategory` String,
    `itemid` String,
    `itemname` String,
    `itemoriginalqty` Nullable(Int32),
    `itemqty` Nullable(Int32),
    `itemshorted` Nullable(Int32),
    `itemsplitacrosscrates` String,
    `itemtype` String,
    `itemweight` String,
    `manufacturedate` Nullable(Date),
    `mrpbatch` String,
    `offertext` String,
    `ordertype` String,
    `primelineno` String,
    `returnorderid` String,
    `returnqty` String,
    `returnreason` String,
    `returnreasoncode` String,
    `safetyfactorqty` String,
    `salesorderid` String,
    `sellingprice` String,
    `sgstperc` String,
    `shipbydate` Nullable(Date),
    `shipmentid` String,
    `shorttype` String,
    `soshipmentlinekey` String,
    `t_imagepath` String,
    `unitsellingbaseprice` String,
    `updateddate` Nullable(Date),
    `updatedtime` String,
    `z_imagepath` String,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(created_ts)
ORDER BY id
SETTINGS index_granularity = 8192;

-- silver.sz_itemvendormapping (MergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_itemvendormapping
(
    `batch_id` String,
    `created_by` String,
    `id` String,
    `articleid` String,
    `fccode` String,
    `fixedvendor` String,
    `updateddate` Nullable(Int32),
    `updatedmonth` Nullable(Int32),
    `updatedtime` Nullable(String),
    `updatedts` Nullable(String),
    `created_ts` DateTime DEFAULT now()
)
ENGINE = MergeTree
ORDER BY (fccode, articleid)
SETTINGS index_granularity = 8192;

-- silver.sz_leave_threshold (MergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_leave_threshold
(
    `fc_code` String,
    `leave_threshold_days` Int32,
    `default_leave_threshold_days` Int32,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = MergeTree
PRIMARY KEY fc_code
ORDER BY fc_code
SETTINGS index_granularity = 8192;

-- silver.sz_mb51 (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_mb51
(
    `batch_id` String,
    `purchase_order` String,
    `posting_date` Date,
    `event_date` Date,
    `created_by` String,
    `created_ts` DateTime
)
ENGINE = ReplacingMergeTree(created_ts)
ORDER BY (purchase_order, posting_date)
SETTINGS index_granularity = 8192;

-- silver.sz_me2n (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_me2n
(
    `batch_id` String,
    `purchasing_document` String,
    `plant` String,
    `material` String,
    `vendor_supplying_plant` String,
    `document_date` Date,
    `event_date` Date,
    `created_by` String,
    `created_ts` DateTime
)
ENGINE = ReplacingMergeTree(created_ts)
ORDER BY (plant, purchasing_document, material)
SETTINGS index_granularity = 8192;

-- silver.sz_monthly_da_incentive (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_monthly_da_incentive
(
    `fc_code` String,
    `activity_date` Date,
    `da_id` String,
    `attendance_incentive` Int32,
    `avg_no_of_shipments_delivered` Float64,
    `da_name` String,
    `employee_code` String,
    `employee_job_type` String,
    `fc_name` String,
    `high_complexity_incentive` Int32,
    `high_complexity_shipments_count` Int32,
    `low_complexity_incentive` Int32,
    `low_complexity_shipments_count` Int32,
    `medium_complexity_incentive` Int32,
    `medium_complexity_shipments_count` Int32,
    `monthly_attendance_incentive_capping` Int32,
    `monthly_shipment_threshold` Int32,
    `multi_trip_incentive` Int32,
    `present_days` Int32,
    `total_can_earn_amount` Int32,
    `total_delivered_shipments_count` Int32,
    `total_incentive` Int32,
    `total_shipment_delivered_in_multi_trip` Int32,
    `total_trips_count` Int32,
    `updated_date` Date,
    `updated_time` String,
    `last_updated_ts` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(last_updated_ts)
PRIMARY KEY (fc_code, activity_date, da_id)
ORDER BY (fc_code, activity_date, da_id)
SETTINGS index_granularity = 8192;

-- silver.sz_multi_trip_incentive_rule (MergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_multi_trip_incentive_rule
(
    `fc_code` LowCardinality(String),
    `effective_from` UInt8,
    `effective_till` UInt8,
    `shipment_delivery_threshold_day` UInt16,
    `incentive_per_shipment` UInt16,
    `is_active` Int8,
    `resource_type` LowCardinality(String),
    `event_time` DateTime DEFAULT now()
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(event_time)
ORDER BY (fc_code, resource_type)
SETTINGS index_granularity = 8192;

-- silver.sz_ordersraw (MergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_ordersraw
(
    `batch_id` String,
    `created_by` String,
    `id` String,
    `actualbilledvalue` String,
    `appstatus` String,
    `appstatuscode` String,
    `attemptdate` Date,
    `attemptreason` String,
    `attempttime` String,
    `bookedvalue` String,
    `cancellationdate` Date,
    `cancellationtime` String,
    `channel` String,
    `cluster` String,
    `createddate` Date,
    `createdtime` String,
    `customeraddress` String,
    `customercancelledvalue` String,
    `customercity` String,
    `customercontactno` String,
    `customeremailid` String,
    `customerid` String,
    `customername` String,
    `customertype` String,
    `dadevicecontactno` String,
    `dcpackshortqty` String,
    `dcplant` String,
    `dcshipmentid` String,
    `dcshipmenttype` String,
    `dcshortqty` String,
    `dcwaveshortqty` String,
    `deliveredatpupdate` Date,
    `deliveredatpuptime` String,
    `deliveryassociate` String,
    `deliveryassociatecontactno` String,
    `deliveryassociateid` String,
    `deliverycharges` String,
    `deliverycomments` String,
    `deliverydate` Date,
    `deliverydateoffline` Date,
    `deliverydateonline` Date,
    `deliverylocationlat` String,
    `deliverylocationlong` String,
    `deliverymonth` String,
    `deliveryplant` String,
    `deliverytime` String,
    `deliverytimeoffline` String,
    `deliverytimeonline` String,
    `deliveryvehicletype` String,
    `destinationlattitude` String,
    `destinationlongitude` String,
    `discount` String,
    `distancebetweencustomeranddaml` String,
    `drivercontactnumber` String,
    `driverid` String,
    `drivername` String,
    `expecteddeposittime` String,
    `expectedshippedtime` String,
    `fccode` String,
    `groupcrateaction` String,
    `groupcrateids` String,
    `hasaddon` String,
    `hasgroupcrate` String,
    `iattempteddate` Date,
    `iattemptedtime` String,
    `ideliverydate` Date,
    `ideliverytime` String,
    `invoiceamount` String,
    `invoicedate` Date,
    `invoicenumber` String,
    `invoicetime` String,
    `iorderdate` Date,
    `iordertime` String,
    `iscancellationinprogress` String,
    `isdapersonaldevice` String,
    `isenttopupdate` Date,
    `isenttopuptime` String,
    `isfullshort` String,
    `islotdate` Date,
    `islottime` String,
    `ismergeorder` String,
    `ispromoorder` String,
    `istopuporder` String,
    `itemdetails` String,
    `iupdateddate` Date,
    `iupdatedtime` String,
    `mergedvalue` String,
    `mobileotp` String,
    `noofcrates` String,
    `omsstatus` String,
    `omsstatuscode` String,
    `orderdate` Date,
    `orderheaderkey` String,
    `orderid` String,
    `orderloadingstatus` String,
    `ordermonth` String,
    `ordertime` String,
    `ordertype` String,
    `ordervalue` String,
    `paymentgateway` String,
    `paymenttype` String,
    `paymode` String,
    `pickupenddate` Date,
    `pickupendtime` String,
    `pickupstartdate` Date,
    `pickupstarttime` String,
    `pincode` String,
    `polygonname` String,
    `pupaddress` String,
    `pupcode` String,
    `pupname` String,
    `pupphoneno` String,
    `readyforcustomerpickupdate` Date,
    `readyforcustomerpickuptime` String,
    `reason` String,
    `reattemptcount` String,
    `receivedatpupdate` Date,
    `receivedatpuptime` String,
    `recentstatusdate` Date,
    `recentstatustime` String,
    `recentupdatedate` Date,
    `recentupdatedtime` String,
    `returndeliverycharges` String,
    `returnordertype` String,
    `returnordervalue` String,
    `returnvalue` String,
    `reviseddate` Date,
    `revisedetasmstime` String,
    `revisedtime` String,
    `routename` String,
    `shipmentid` String,
    `shippeddate` Date,
    `shippedtime` String,
    `shippingphone` String,
    `slotdate` Date,
    `slotendtime` String,
    `slotstarttime` String,
    `slottime` String,
    `smslinknumber` String,
    `statusgroup` String,
    `subcluster` String,
    `toid` String,
    `totalcancelledqty` String,
    `totalcess` String,
    `totalcsgt` String,
    `totalitems` String,
    `totalitemsqty` String,
    `totalsgst` String,
    `totalweight` String,
    `transactionid` String,
    `transportername` String,
    `tripid` String,
    `unattemptcount` String,
    `upccode` String,
    `vehiclecapacity` String,
    `vehicleid` String,
    `vehicleno` String,
    `vehicletype` String,
    `waveid` String,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(deliverydate)
ORDER BY (deliverydate, shipmentid)
SETTINGS index_granularity = 8192;

-- silver.sz_outbounddelivery (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_outbounddelivery
(
    `batch_id` String,
    `created_by` String,
    `toid` String,
    `appstatus` String,
    `appstatuscode` String,
    `cluster` String,
    `createdts` DateTime,
    `distancecategory` String,
    `fccode` String,
    `neededbydate` String,
    `outbounddeliveryid` String,
    `outbounddeliveryids` Array(String),
    `pickzone` String,
    `plantaddress` String,
    `plantcode` String,
    `plantname` String,
    `prnumber` String,
    `receivedts` DateTime,
    `sapstatus` String,
    `totype` String,
    `updatedts` DateTime,
    `waveid` String,
    `wavereleasets` DateTime,
    `wmsstatus` String,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree
PARTITION BY toYYYYMM(receivedts)
ORDER BY totype
SETTINGS index_granularity = 8192;

-- silver.sz_outofstockviewv2 (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_outofstockviewv2
(
    `batch_id` String,
    `created_by` String,
    `fccode` String,
    `activitydate` Date,
    `articleclass` String,
    `createddate` Date,
    `createdtime` String,
    `livecount` Int32,
    `ooscount` Int32,
    `oospercentage` Float64,
    `updateddate` Date,
    `updatedtime` String,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree
PARTITION BY toYYYYMM(activitydate)
ORDER BY (activitydate, fccode, articleclass)
SETTINGS index_granularity = 8192;

-- silver.sz_outofstockviewv2_local (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_outofstockviewv2_local
(
    `batch_id` String,
    `created_by` String,
    `fccode` String,
    `activitydate` Date,
    `articleclass` String,
    `createddate` Date,
    `createdtime` String,
    `livecount` Int32,
    `ooscount` Int32,
    `oospercentage` Float64,
    `updateddate` Date,
    `updatedtime` String,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree
PARTITION BY toYYYYMM(activitydate)
ORDER BY (activitydate, fccode)
SETTINGS index_granularity = 8192;

-- silver.sz_performance_categories (MergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_performance_categories
(
    `category_id` Int8,
    `category_name` LowCardinality(String),
    `created_ts` DateTime DEFAULT now()
)
ENGINE = MergeTree
PRIMARY KEY category_id
ORDER BY category_id
SETTINGS index_granularity = 8192;

-- silver.sz_pickjobraw (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_pickjobraw
(
    `batch_id` String,
    `created_by` String,
    `fccode` String,
    `shipmentid` String,
    `pickjobno` String,
    `assignedforpickdate` Nullable(Date),
    `assignedforpicktime` String,
    `createddate` Nullable(Date),
    `createtime` String,
    `dcshipmenttype` String,
    `deliveryexpectedactualdiff` String,
    `depositexpectedactualdiff` String,
    `destinationzone` String,
    `employeejobtype` String,
    `expdeposittime` String,
    `expectedpickstarttime` String,
    `expectedshippedtime` String,
    `idepositeddate` Nullable(Date),
    `idepositedtime` String,
    `ipickcompleteddate` Nullable(Date),
    `ipickcompletedtime` String,
    `ipickjobassigneddate` Nullable(Date),
    `ipickjobassignedtime` String,
    `ipickjobinpickingdate` Nullable(Date),
    `ipickjobinpickingtime` String,
    `ipickstarteddate` Nullable(Date),
    `ipickstartedtime` String,
    `islotdate` Nullable(Date),
    `ismultipick` String,
    `isterminated` String,
    `iupdateddate` Nullable(Date),
    `iupdatedtime` String,
    `iwavereleaseddate` Nullable(Date),
    `iwavereleasedtime` String,
    `loadeddate` Nullable(Date),
    `loadedtime` String,
    `multipickeligible` String,
    `noofcratesdeposited` String,
    `ordertype` String,
    `packeditemcount` String,
    `packeditemquantity` String,
    `performqc` String,
    `pickjobassigntype` String,
    `pickjobtype` String,
    `pickstartexpectedactualdiff` String,
    `pickstartwaittime` String,
    `pickzone` String,
    `printlabeldate` Nullable(Date),
    `printlabeltime` String,
    `qcstatus` String,
    `qctaggedtype` String,
    `shipmentdepositeddate` Nullable(Date),
    `shipmentdepositedtime` String,
    `shipmentgroupid` String,
    `shipmentinpickingdate` Nullable(Date),
    `shipmentinpickingtime` String,
    `shipmentkey` String,
    `shipmentpickcompletedate` Nullable(Date),
    `shipmentpickcompletetime` String,
    `shipmentpickstarteddate` Nullable(Date),
    `shipmentpickstartedtime` String,
    `shipmentqccompletedate` Nullable(Date),
    `shipmentqccompletetime` String,
    `shipmentqcstartdate` Nullable(Date),
    `shipmentqcstarttime` String,
    `shipmentrecentstatus` String,
    `shipmentrecentstatuscode` String,
    `shipmentshippeddate` Nullable(Date),
    `shipmentshippedtime` String,
    `shipmenttimespent` String,
    `shipmentuuid` String,
    `shippedexpectedactualdiff` String,
    `shippedwaittime` String,
    `shopperemployeeid` String,
    `slotdate` Nullable(Date),
    `tasks` String,
    `tenure` String,
    `terminateddate` Nullable(Date),
    `terminatedtime` String,
    `userid` String,
    `username` String,
    `waveid` String,
    `wavereleasedate` Nullable(Date),
    `wavereleasetime` String,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(created_ts)
PARTITION BY fccode
ORDER BY (shipmentid, pickjobno)
SETTINGS index_granularity = 8192;

-- silver.sz_pincode_complexity_mapping (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_pincode_complexity_mapping
(
    `id` String,
    `fc_code` String,
    `pincode` String,
    `complexity` UInt8,
    `effective_from` Date,
    `effective_till` Date,
    `sdp_ticket_id` Nullable(String),
    `is_active` UInt8,
    `updated_by` Nullable(String),
    `updated_ts` DateTime,
    `event_time` DateTime
)
ENGINE = ReplacingMergeTree(event_time)
ORDER BY (fc_code, pincode, effective_from)
SETTINGS index_granularity = 8192;

-- silver.sz_pincode_complexity_mapping_temp (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_pincode_complexity_mapping_temp
(
    `id` String,
    `fc_code` String,
    `pincode` String,
    `complexity` UInt8,
    `effective_from` Date,
    `effective_till` Date,
    `sdp_ticket_id` Nullable(String),
    `is_active` UInt8,
    `updated_by` Nullable(String),
    `updated_ts` DateTime,
    `event_time` DateTime
)
ENGINE = ReplacingMergeTree(event_time)
ORDER BY (fc_code, pincode, effective_from)
SETTINGS index_granularity = 8192;

-- silver.sz_pincode_complexity_mapping_test (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_pincode_complexity_mapping_test
(
    `id` String,
    `fc_code` String,
    `pincode` String,
    `complexity` UInt8,
    `effective_from` Date,
    `effective_till` Date,
    `sdp_ticket_id` String,
    `is_active` UInt8,
    `updated_by` String,
    `updated_ts` DateTime,
    `event_time` DateTime
)
ENGINE = ReplacingMergeTree(event_time)
ORDER BY (fc_code, pincode, effective_from)
SETTINGS index_granularity = 8192;

-- silver.sz_pincode_incentive_rule (MergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_pincode_incentive_rule
(
    `fc_code` LowCardinality(String),
    `effective_from` Date,
    `effective_till` Date DEFAULT toDate('2121-01-21'),
    `resource_type` LowCardinality(String),
    `employment_type` LowCardinality(String),
    `da_tenure` LowCardinality(String),
    `fc_tenure` LowCardinality(String),
    `monthly_shipment_threshold` UInt16,
    `high_complexity_incentive` UInt16,
    `medium_complexity_incentive` UInt16,
    `low_complexity_incentive` UInt16,
    `is_active` UInt8,
    `grace_period` UInt8,
    `early_delivery_penalty` UInt8,
    `customer_complaint_penalty` UInt8,
    `maximum_penalty_cap` UInt8,
    `updated_by` String,
    `updated_date` Date,
    `sdp_ticket_id` String,
    `event_time` DateTime DEFAULT now()
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(effective_from)
ORDER BY (fc_code, effective_from, resource_type, employment_type, da_tenure, fc_tenure)
SETTINGS index_granularity = 8192;

-- silver.sz_pricing_report (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_pricing_report
(
    `batch_id` String,
    `created_by` String,
    `event_date` Date,
    `received_at` DateTime,
    `source` Nullable(String),
    `file_name` String,
    `product_name` Nullable(String),
    `sku` String DEFAULT '',
    `brand` Nullable(String),
    `category` Nullable(String),
    `position` Nullable(String),
    `city` String,
    `pincode` Nullable(String),
    `date` Date DEFAULT '1970-01-01',
    `time` Nullable(String),
    `dmart_in_price` Nullable(Float64),
    `dmart_in_mrp` Nullable(Float64),
    `dmart_in_stock_status` Nullable(String),
    `dmart_in_cache_url` Nullable(String),
    `amazon_price` Nullable(Float64),
    `amazon_mrp` Nullable(Float64),
    `amazon_stock_status` Nullable(String),
    `amazon_cache_url` Nullable(String),
    `amazon_delivery_fee` Nullable(Float64),
    `amazon_selling_price` Nullable(Float64),
    `jiomart_in_price` Nullable(Float64),
    `jiomart_in_mrp` Nullable(Float64),
    `jiomart_in_stock_status` Nullable(String),
    `jiomart_in_cache_url` Nullable(String),
    `bigbasket_mum_price` Nullable(Float64),
    `bigbasket_mum_mrp` Nullable(Float64),
    `bigbasket_mum_stock_status` Nullable(String),
    `bigbasket_mum_cache_url` Nullable(String),
    `zepto_price` Nullable(Float64),
    `zepto_mrp` Nullable(Float64),
    `zepto_in_stock_status` Nullable(String),
    `zepto_cache_url` Nullable(String),
    `blinkit_in_price` Nullable(Float64),
    `blinkit_in_mrp` Nullable(Float64),
    `blinkit_in_stock_status` Nullable(String),
    `blinkit_in_cache_url` Nullable(String),
    `swiggy_price` Nullable(Float64),
    `swiggy_mrp` Nullable(Float64),
    `swiggy_stock_status` Nullable(String),
    `swiggy_cache_url` Nullable(String),
    `flipkart_price` Nullable(Float64),
    `flipkart_mrp` Nullable(Float64),
    `flipkart_stock_status` Nullable(String),
    `flipkart_cache_url` Nullable(String),
    `kpnfresh_price` Nullable(Float64),
    `kpnfresh_mrp` Nullable(Float64),
    `kpnfresh_stock_status` Nullable(String),
    `kpnfresh_cache_url` Nullable(String),
    `counts_of_mrp_match` Nullable(Int32),
    `lowest_sp_retailer` Nullable(String),
    `lowest_sp_retailer_name` Nullable(String),
    `second_position_competitor` Nullable(String),
    `price_can_increase_upto` Nullable(Float64),
    `percent_can_increase_upto` Nullable(Float64),
    `opportunity_exists_since_days` Nullable(Int32),
    `created_ts` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree
PARTITION BY toYYYYMM(received_at)
ORDER BY (city, date, sku, received_at)
SETTINGS index_granularity = 8192;

-- silver.sz_product_customers (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_product_customers
(
    `event_date` Date,
    `member_id` Int64,
    `first_date` Date,
    `last_date` Date,
    `first_month` Int32,
    `last_month` Int32,
    `first_year` Int32,
    `last_year` Int32,
    `first_fc` String,
    `last_fc` String,
    `pup_orders` Int32,
    `hd_orders` Int32,
    `total_orders` Int32,
    `first_delivery` String,
    `first_node` String,
    `first_pincode` Float64,
    `first_form` String,
    `first_city` String,
    `last_delivery` String,
    `last_node` String,
    `last_pincode` Float64,
    `last_city` String,
    `time_since_last` Int32,
    `frequency` Int32,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(event_date)
ORDER BY member_id
SETTINGS index_granularity = 8192;

-- silver.sz_product_orders (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_product_orders
(
    `batch_id` String,
    `created_by` String,
    `event_date` Date,
    `order_date` Date,
    `order_time` String,
    `orders_id` Int64,
    `member_id` Int64,
    `logon_id` String,
    `first_order` String,
    `slot_date` Nullable(Date),
    `slot` String,
    `pickup_type` String,
    `pickup_node` String,
    `pincode` Nullable(Float64),
    `cart_total` Float64,
    `delivery_charges` Float64,
    `total_price` Float64,
    `payment_type` String,
    `line_items` Nullable(Int32),
    `total_qty` Int32,
    `order_type` String,
    `orm_order` Nullable(Float64),
    `merged_value` Nullable(Float64),
    `form_factor` String,
    `fc_code` String,
    `year` Int32,
    `month` Int32,
    `city` String,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(event_date)
PARTITION BY (year, month)
ORDER BY (order_date, fc_code, orders_id)
SETTINGS index_granularity = 8192;

-- silver.sz_region (MergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_region
(
    `fc_code` LowCardinality(String),
    `region` LowCardinality(String),
    `state` LowCardinality(String),
    `city` LowCardinality(String),
    `created_ts` DateTime DEFAULT now()
)
ENGINE = MergeTree
PRIMARY KEY fc_code
ORDER BY (fc_code, region, state, city)
SETTINGS index_granularity = 8192;

-- silver.sz_resource_level_productivity (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_resource_level_productivity
(
    `resource_type` String,
    `job_type` String,
    `log_date` Date,
    `id` String,
    `fc_code` String,
    `productivity_count` UInt32,
    `entity_id` String,
    `event_ts` DateTime,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(created_ts)
PARTITION BY (fc_code, resource_type)
PRIMARY KEY fc_code
ORDER BY (fc_code, log_date, resource_type, job_type, id)
SETTINGS index_granularity = 8192;

-- silver.sz_resource_productivity_pc (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_resource_productivity_pc
(
    `fc_code` LowCardinality(String),
    `month_year` Date,
    `category_name` LowCardinality(String),
    `category_id` UInt8,
    `label` LowCardinality(String),
    `label_id` UInt8,
    `da_full_time` Int32,
    `da_part_time` Int32,
    `shoppers_full_time` Int32,
    `shoppers_part_time` Int32,
    `refiller_full_time` Int32,
    `refiller_part_time` Int32,
    `last_mile_loader_full_time` Int32,
    `last_mile_loader_part_time` Int32,
    `vehicle` Int32,
    `dcd` Int32,
    `created_ts` DateTime DEFAULT now(),
    `dpd` Int32
)
ENGINE = ReplacingMergeTree(created_ts)
PARTITION BY toYYYYMM(month_year)
PRIMARY KEY (month_year, fc_code, category_id, label_id)
ORDER BY (month_year, fc_code, category_id, label_id)
SETTINGS index_granularity = 8192;

-- silver.sz_resource_type_config (MergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_resource_type_config
(
    `resource_type` String,
    `threshold` Int8,
    `created_at` DateTime DEFAULT now()
)
ENGINE = MergeTree
ORDER BY resource_type
SETTINGS index_granularity = 8192;

-- silver.sz_resource_type_table (MergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_resource_type_table
(
    `resource_type` String,
    `created_at` DateTime DEFAULT now()
)
ENGINE = MergeTree
ORDER BY resource_type
SETTINGS index_granularity = 8192;

-- silver.sz_shipment (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_shipment
(
    `shipment_id` String,
    `actual_billed_value` Nullable(Float64),
    `app_status` Nullable(String),
    `app_status_code` Nullable(String),
    `attempt_date` Nullable(String),
    `attempt_reason` Nullable(String),
    `attempt_time` Nullable(String),
    `booked_value` Nullable(Float64),
    `cancellation_date` Nullable(Int32),
    `cancellation_time` Nullable(Int32),
    `channel` Nullable(String),
    `cluster` Nullable(String),
    `created_date` Nullable(String),
    `created_time` Nullable(String),
    `customer_address` Nullable(String),
    `customer_cancelled_value` Nullable(Float64),
    `customer_city` Nullable(String),
    `customer_contact_no` Nullable(String),
    `customer_email_id` Nullable(String),
    `customer_id` Nullable(String),
    `customer_name` Nullable(String),
    `customer_type` Nullable(String),
    `da_device_contact_no` Nullable(String),
    `dc_pack_short_qty` Nullable(Int32),
    `dc_plant` Nullable(String),
    `dc_shipment_id` Nullable(String),
    `dc_shipment_type` Nullable(String),
    `dc_short_qty` Nullable(Int32),
    `dc_wave_short_qty` Nullable(Int32),
    `delivered_at_pup_date` Nullable(String),
    `delivered_at_pup_time` Nullable(String),
    `delivery_associate` Nullable(String),
    `delivery_associate_contact_no` Nullable(String),
    `delivery_associate_id` Nullable(String),
    `delivery_charges` Nullable(Float64),
    `delivery_comments` Nullable(String),
    `delivery_date` Nullable(String),
    `delivery_date_offline` Nullable(Int32),
    `delivery_date_online` Nullable(Int32),
    `delivery_location_lat` Nullable(String),
    `delivery_location_long` Nullable(String),
    `delivery_month` Nullable(Int32),
    `delivery_plant` Nullable(String),
    `delivery_time` Nullable(String),
    `delivery_time_offline` Nullable(Int32),
    `delivery_time_online` Nullable(Int32),
    `destination_lattitude` Nullable(String),
    `destination_longitude` Nullable(String),
    `discount` Nullable(Float64),
    `distance_between_customer_and_daml` Nullable(String),
    `driver_contact_number` Nullable(String),
    `driver_id` Nullable(String),
    `driver_name` Nullable(String),
    `expected_deposit_time` Nullable(String),
    `expected_shipped_time` Nullable(String),
    `fc_code` Nullable(String),
    `group_crate_action` Nullable(String),
    `group_crate_ids` Nullable(String),
    `has_addon` Nullable(String),
    `has_group_crate` Nullable(String),
    `i_attempted_date` Nullable(Int32),
    `i_attempted_time` Nullable(Int32),
    `i_delivery_date` Nullable(Int32),
    `i_delivery_time` Nullable(Int32),
    `invoice_amount` Nullable(Float64),
    `invoice_date` Nullable(String),
    `invoice_number` Nullable(String),
    `invoice_time` Nullable(String),
    `i_order_date` Nullable(Int32),
    `i_order_time` Nullable(Int32),
    `is_cancellation_in_progress` Nullable(String),
    `is_da_personal_device` Nullable(String),
    `i_sent_to_pup_date` Nullable(Int32),
    `i_sent_to_pup_time` Nullable(Int32),
    `is_full_short` Nullable(Bool),
    `i_slot_date` Nullable(Int32),
    `i_slot_time` Nullable(Int32),
    `is_merge_order` Nullable(Bool),
    `is_promo_order` Nullable(String),
    `is_top_up_order` Nullable(Bool),
    `item_details` Nullable(String),
    `i_updated_date` Nullable(Int32),
    `i_updated_time` Nullable(Int32),
    `merged_value` Nullable(Float64),
    `mobile_otp` Nullable(String),
    `no_of_crates` Nullable(Int32),
    `oms_status` Nullable(String),
    `oms_status_code` Nullable(String),
    `order_date` Nullable(String),
    `order_header_key` Nullable(String),
    `order_id` Nullable(String),
    `order_loading_status` Nullable(String),
    `order_month` Nullable(Int32),
    `order_time` Nullable(String),
    `order_type` Nullable(String),
    `order_value` Nullable(Float64),
    `payment_gateway` Nullable(String),
    `payment_type` Nullable(String),
    `pay_mode` Nullable(String),
    `pickup_end_date` Nullable(String),
    `pickup_end_time` Nullable(String),
    `pickup_start_date` Nullable(String),
    `pickup_start_time` Nullable(String),
    `pincode` Nullable(String),
    `pup_address` Nullable(String),
    `pup_code` Nullable(String),
    `pup_name` Nullable(String),
    `pup_phone_no` Nullable(String),
    `ready_for_customer_pickup_date` Nullable(String),
    `ready_for_customer_pickup_time` Nullable(String),
    `reason` Nullable(String),
    `re_attempt_count` Nullable(Int32),
    `received_at_pup_date` Nullable(String),
    `received_at_pup_time` Nullable(String),
    `recent_status_date` Nullable(String),
    `recent_status_time` Nullable(String),
    `recent_update_date` Nullable(String),
    `recent_updated_time` Nullable(String),
    `return_delivery_charges` Nullable(Float64),
    `return_order_type` Nullable(String),
    `return_order_value` Nullable(Float64),
    `return_value` Nullable(Float64),
    `revised_date` Nullable(String),
    `revised_eta_sms_time` Nullable(String),
    `revised_time` Nullable(String),
    `route_name` Nullable(String),
    `shipped_date` Nullable(String),
    `shipped_time` Nullable(String),
    `shipping_phone` Nullable(String),
    `slot_date` Nullable(String),
    `slot_end_time` Nullable(String),
    `slot_start_time` Nullable(String),
    `slot_time` Nullable(String),
    `sms_link_number` Nullable(String),
    `status_group` Nullable(String),
    `sub_cluster` Nullable(String),
    `to_id` Nullable(String),
    `total_cancelled_qty` Nullable(Int32),
    `total_cess` Nullable(String),
    `total_csgt` Nullable(String),
    `total_items` Nullable(Int32),
    `total_items_qty` Nullable(Int32),
    `total_sgst` Nullable(String),
    `transaction_id` Nullable(String),
    `transporter_name` Nullable(String),
    `trip_id` Nullable(String),
    `un_attempt_count` Nullable(Int32),
    `upc_code` Nullable(String),
    `vehicle_capacity` Nullable(String),
    `vehicle_id` Nullable(String),
    `vehicle_no` Nullable(String),
    `vehicle_type` Nullable(String),
    `wave_id` Nullable(String),
    `log_date` Nullable(String),
    `shipment_type` Nullable(String),
    `delivery_type` Nullable(String),
    `event_ts` DateTime,
    `updated_ts` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(event_ts)
ORDER BY shipment_id
SETTINGS index_granularity = 8192;

-- silver.sz_shipment_temp (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_shipment_temp
(
    `shipment_id` String,
    `actual_billed_value` Nullable(Float64),
    `app_status` Nullable(String),
    `app_status_code` Nullable(String),
    `attempt_date` Nullable(String),
    `attempt_reason` Nullable(String),
    `attempt_time` Nullable(String),
    `booked_value` Nullable(Float64),
    `cancellation_date` Nullable(Int32),
    `cancellation_time` Nullable(Int32),
    `channel` Nullable(String),
    `cluster` Nullable(String),
    `created_date` Nullable(String),
    `created_time` Nullable(String),
    `customer_address` Nullable(String),
    `customer_cancelled_value` Nullable(Float64),
    `customer_city` Nullable(String),
    `customer_contact_no` Nullable(String),
    `customer_email_id` Nullable(String),
    `customer_id` Nullable(String),
    `customer_name` Nullable(String),
    `customer_type` Nullable(String),
    `da_device_contact_no` Nullable(String),
    `dc_pack_short_qty` Nullable(Int32),
    `dc_plant` Nullable(String),
    `dc_shipment_id` Nullable(String),
    `dc_shipment_type` Nullable(String),
    `dc_short_qty` Nullable(Int32),
    `dc_wave_short_qty` Nullable(Int32),
    `delivered_at_pup_date` Nullable(String),
    `delivered_at_pup_time` Nullable(String),
    `delivery_associate` Nullable(String),
    `delivery_associate_contact_no` Nullable(String),
    `delivery_associate_id` Nullable(String),
    `delivery_charges` Nullable(Float64),
    `delivery_comments` Nullable(String),
    `delivery_date` Nullable(String),
    `delivery_date_offline` Nullable(Int32),
    `delivery_date_online` Nullable(Int32),
    `delivery_location_lat` Nullable(String),
    `delivery_location_long` Nullable(String),
    `delivery_month` Nullable(Int32),
    `delivery_plant` Nullable(String),
    `delivery_time` Nullable(String),
    `delivery_time_offline` Nullable(Int32),
    `delivery_time_online` Nullable(Int32),
    `destination_lattitude` Nullable(String),
    `destination_longitude` Nullable(String),
    `discount` Nullable(Float64),
    `distance_between_customer_and_daml` Nullable(String),
    `driver_contact_number` Nullable(String),
    `driver_id` Nullable(String),
    `driver_name` Nullable(String),
    `expected_deposit_time` Nullable(String),
    `expected_shipped_time` Nullable(String),
    `fc_code` Nullable(String),
    `group_crate_action` Nullable(String),
    `group_crate_ids` Nullable(String),
    `has_addon` Nullable(String),
    `has_group_crate` Nullable(String),
    `i_attempted_date` Nullable(Int32),
    `i_attempted_time` Nullable(Int32),
    `i_delivery_date` Nullable(Int32),
    `i_delivery_time` Nullable(Int32),
    `invoice_amount` Nullable(Float64),
    `invoice_date` Nullable(String),
    `invoice_number` Nullable(String),
    `invoice_time` Nullable(String),
    `i_order_date` Nullable(Int32),
    `i_order_time` Nullable(Int32),
    `is_cancellation_in_progress` Nullable(String),
    `is_da_personal_device` Nullable(String),
    `i_sent_to_pup_date` Nullable(Int32),
    `i_sent_to_pup_time` Nullable(Int32),
    `is_full_short` Nullable(Bool),
    `i_slot_date` Nullable(Int32),
    `i_slot_time` Nullable(Int32),
    `is_merge_order` Nullable(Bool),
    `is_promo_order` Nullable(String),
    `is_top_up_order` Nullable(Bool),
    `item_details` Nullable(String),
    `i_updated_date` Nullable(Int32),
    `i_updated_time` Nullable(Int32),
    `merged_value` Nullable(Float64),
    `mobile_otp` Nullable(String),
    `no_of_crates` Nullable(Int32),
    `oms_status` Nullable(String),
    `oms_status_code` Nullable(String),
    `order_date` Nullable(String),
    `order_header_key` Nullable(String),
    `order_id` Nullable(String),
    `order_loading_status` Nullable(String),
    `order_month` Nullable(Int32),
    `order_time` Nullable(String),
    `order_type` Nullable(String),
    `order_value` Nullable(Float64),
    `payment_gateway` Nullable(String),
    `payment_type` Nullable(String),
    `pay_mode` Nullable(String),
    `pickup_end_date` Nullable(String),
    `pickup_end_time` Nullable(String),
    `pickup_start_date` Nullable(String),
    `pickup_start_time` Nullable(String),
    `pincode` Nullable(String),
    `pup_address` Nullable(String),
    `pup_code` Nullable(String),
    `pup_name` Nullable(String),
    `pup_phone_no` Nullable(String),
    `ready_for_customer_pickup_date` Nullable(String),
    `ready_for_customer_pickup_time` Nullable(String),
    `reason` Nullable(String),
    `re_attempt_count` Nullable(Int32),
    `received_at_pup_date` Nullable(String),
    `received_at_pup_time` Nullable(String),
    `recent_status_date` Nullable(String),
    `recent_status_time` Nullable(String),
    `recent_update_date` Nullable(String),
    `recent_updated_time` Nullable(String),
    `return_delivery_charges` Nullable(Float64),
    `return_order_type` Nullable(String),
    `return_order_value` Nullable(Float64),
    `return_value` Nullable(Float64),
    `revised_date` Nullable(String),
    `revised_eta_sms_time` Nullable(String),
    `revised_time` Nullable(String),
    `route_name` Nullable(String),
    `shipped_date` Nullable(String),
    `shipped_time` Nullable(String),
    `shipping_phone` Nullable(String),
    `slot_date` Nullable(String),
    `slot_end_time` Nullable(String),
    `slot_start_time` Nullable(String),
    `slot_time` Nullable(String),
    `sms_link_number` Nullable(String),
    `status_group` Nullable(String),
    `sub_cluster` Nullable(String),
    `to_id` Nullable(String),
    `total_cancelled_qty` Nullable(Int32),
    `total_cess` Nullable(String),
    `total_csgt` Nullable(String),
    `total_items` Nullable(Int32),
    `total_items_qty` Nullable(Int32),
    `total_sgst` Nullable(String),
    `transaction_id` Nullable(String),
    `transporter_name` Nullable(String),
    `trip_id` Nullable(String),
    `un_attempt_count` Nullable(Int32),
    `upc_code` Nullable(String),
    `vehicle_capacity` Nullable(String),
    `vehicle_id` Nullable(String),
    `vehicle_no` Nullable(String),
    `vehicle_type` Nullable(String),
    `wave_id` Nullable(String),
    `log_date` Nullable(String),
    `shipment_type` Nullable(String),
    `event_ts` DateTime,
    `updated_ts` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(event_ts)
ORDER BY shipment_id
SETTINGS index_granularity = 8192;

-- silver.sz_shopper_productivity (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_shopper_productivity
(
    `fc_code` LowCardinality(String),
    `fc_name` LowCardinality(String),
    `log_date` Date,
    `distinct_shoppers` Int32,
    `distinct_full_time_shoppers` Int32,
    `distinct_part_time_shoppers` Int32,
    `distinct_regular_pick_shoppers` Int32,
    `distinct_regular_pick_full_time_shoppers` Int32,
    `distinct_regular_pick_part_time_shoppers` Int32,
    `distinct_group_pick_shoppers` Int32,
    `regular_pick_packed_count` Int32,
    `group_pick_packed_count` Int32,
    `items_packed_count` Int32,
    `items_qty_packed_count` Int32,
    `total_cycle_time` Nullable(Int32),
    `deposited_orders_count` Nullable(Int32),
    `deposited_sales_value` Nullable(Int32),
    `items_packed_count_full_time` Int32,
    `items_packed_count_part_time` Int32,
    `items_qty_packed_count_full_time` Int32,
    `items_qty_packed_count_part_time` Int32,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(created_ts)
PARTITION BY toYYYYMM(log_date)
PRIMARY KEY (log_date, fc_code)
ORDER BY (log_date, fc_code)
SETTINGS index_granularity = 8192;

-- silver.sz_tat (MergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_tat
(
    `batch_id` String,
    `calendar_year_month` String,
    `ael_site_id` String,
    `ael_site_name` String,
    `truck_type_key` String,
    `truck_type` String,
    `vehicle_number` String,
    `invoice_number` String,
    `check_in_date` String,
    `check_in_time` String,
    `check_out_date` String,
    `check_out_time` String,
    `hours` Float64,
    `manual_entry_checkin` String,
    `manual_entry_checkout` String,
    `check_in_exception` String,
    `check_out_exception` String,
    `check_in_comments` String,
    `check_out_comments` String,
    `cancelled` String,
    `cancellation_reason` String,
    `created_by` String,
    `created_ts` DateTime
)
ENGINE = MergeTree
ORDER BY batch_id
SETTINGS index_granularity = 8192;

-- silver.sz_top90_ds_report (MergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_top90_ds_report
(
    `batch_id` String,
    `orderid` String,
    `shipment_id` String,
    `oms_status` String,
    `trip_id` String,
    `order_date` String,
    `order_time` String,
    `delivery_date` String,
    `delivery_time` String,
    `delivered_at_pup_date` String,
    `delivered_at_pup_time` String,
    `ready_for_customer_pickup_date` String,
    `ready_for_customer_pickup_time` String,
    `slot_date` String,
    `slot_time` String,
    `order_type` String,
    `dc_shipment_type` String,
    `fc_code` String,
    `pup_code` String,
    `sub_cluster` String,
    `payment_type` String,
    `pay_mode` String,
    `invoice_amount` Float64,
    `delivery_plant` String,
    `delivery_associate_id` String,
    `delivery_associate` String,
    `created_by` String,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = MergeTree
ORDER BY (batch_id, orderid, shipment_id)
SETTINGS index_granularity = 8192;

-- silver.sz_transporter (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_transporter
(
    `transporter` String,
    `city` Nullable(String),
    `created_by` Nullable(String),
    `created_date` Nullable(Int32),
    `created_ts` DateTime,
    `created_time` Nullable(Int32),
    `email` Nullable(String),
    `is_active` Nullable(String),
    `transporter_name` Nullable(String),
    `updated_date` Nullable(Int32),
    `updated_time` Nullable(Int32),
    `updated_ts` DateTime,
    `event_ts` DateTime
)
ENGINE = ReplacingMergeTree(event_ts)
ORDER BY transporter
SETTINGS index_granularity = 8192;

-- silver.sz_trip (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_trip
(
    `trip_id` String,
    `channel` Nullable(String),
    `closed_date` Nullable(String),
    `closed_time` Nullable(String),
    `close_km` Nullable(Int32),
    `cluster` Nullable(String),
    `created_date` Nullable(String),
    `created_time` Nullable(String),
    `da_device_contact_no` Nullable(String),
    `da_employee_id` Nullable(String),
    `db_contatct_no` Nullable(String),
    `db_id` Nullable(String),
    `db_name` Nullable(String),
    `driver_contact_number` Nullable(String),
    `driver_id` Nullable(String),
    `driver_name` Nullable(String),
    `edc_id` Nullable(String),
    `employee_job_type` Nullable(String),
    `ezetap_id` Nullable(String),
    `fc_code` Nullable(String),
    `float_cash` Nullable(String),
    `geo_coded_shipment_count` Nullable(Int32),
    `group_crates_count` Nullable(Int32),
    `i_created_date` Nullable(Int32),
    `i_created_time` Nullable(Int32),
    `i_km_correction_date` Nullable(Int32),
    `i_km_correction_time` Nullable(Int32),
    `is_da_personal_device` Nullable(String),
    `is_drs_printed` Nullable(String),
    `is_vehicle_mapped_via_web` Nullable(Bool),
    `i_trip_closed_date` Nullable(Int32),
    `i_trip_closed_time` Nullable(Int32),
    `i_trip_started_date` Nullable(Int32),
    `i_trip_started_time` Nullable(Int32),
    `i_updated_date` Nullable(Int32),
    `i_updated_time` Nullable(Int32),
    `km_correction_date` Nullable(String),
    `km_correction_time` Nullable(String),
    `km_updated_by` Nullable(String),
    `last_updated_date` Nullable(String),
    `last_updated_time` Nullable(String),
    `mobile_id` Nullable(String),
    `next_seal_no` Nullable(String),
    `open_km` Nullable(Int32),
    `percent_delivered` Nullable(String),
    `percent_deposited` Nullable(String),
    `percent_pick_started` Nullable(String),
    `percent_shipped` Nullable(String),
    `pup_code` Nullable(String),
    `remark_for_transport` Nullable(String),
    `route_name` Nullable(String),
    `seal_no` Nullable(String),
    `sub_cluster` Nullable(String),
    `time_of_first_delivery` Nullable(String),
    `transporter_name` Nullable(String),
    `trip_is_force_loaded` Nullable(String),
    `trip_mode` Nullable(String),
    `trip_slot_date` Nullable(String),
    `trip_slot_time` Nullable(String),
    `trip_start_date` Nullable(String),
    `trip_start_time` Nullable(String),
    `trip_status` Nullable(String),
    `trip_status_code` Nullable(String),
    `trip_total_crates` Nullable(Int32),
    `trip_total_orders` Nullable(Int32),
    `trip_type` Nullable(String),
    `vehicle_capacity` Nullable(String),
    `vehicle_id` Nullable(String),
    `vehicle_no` Nullable(String),
    `vehicle_type` Nullable(String),
    `log_date` Nullable(Date),
    `trip_total_shipments` Nullable(Int32),
    `trip_created_timestamp` Nullable(DateTime),
    `employee_user_id` Nullable(String),
    `employee_id` Nullable(String),
    `event_ts` DateTime,
    `updated_ts` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(event_ts)
ORDER BY trip_id
SETTINGS index_granularity = 8192;

-- silver.sz_trip_scan_data (MergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_trip_scan_data
(
    `batch_id` String,
    `created_by` String,
    `_id` String,
    `keyspace` String,
    `triggerdate` Date,
    `triggertime` String,
    `tablename` String,
    `key` String,
    `partitionDeleted` String,
    `tripid` String,
    `updatedts` String,
    `tripstatuscode` String,
    `tripstatus` String,
    `fccode` String,
    `transportername` String,
    `vehicleid` String,
    `vehicletype` String,
    `loadedboxcount` String,
    `plantcodes` String,
    `clusters` String,
    `totypes` String,
    `distancecategories` String,
    `ewaybillnumbers` String,
    `resourcesmappedchannel` String,
    `createdts` String,
    `isewaybillprinted` String,
    `ismanualreceived` String,
    `sealno` String,
    `nextsealno` String,
    `drivermobileno` String,
    `driverid` String,
    `drivername` String,
    `tripstarttime` String,
    `tripendtime` String,
    `tripopenkm` String,
    `tripclosekm` String,
    `closedts` String,
    `isoneway` String,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(triggerdate)
ORDER BY (triggerdate, key, _id)
SETTINGS index_granularity = 8192;

-- silver.sz_trip_temp (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_trip_temp
(
    `trip_id` String,
    `channel` Nullable(String),
    `closed_date` Nullable(String),
    `closed_time` Nullable(String),
    `close_km` Nullable(Int32),
    `cluster` Nullable(String),
    `created_date` Nullable(String),
    `created_time` Nullable(String),
    `da_device_contact_no` Nullable(String),
    `da_employee_id` Nullable(String),
    `db_contatct_no` Nullable(String),
    `db_id` Nullable(String),
    `db_name` Nullable(String),
    `driver_contact_number` Nullable(String),
    `driver_id` Nullable(String),
    `driver_name` Nullable(String),
    `edc_id` Nullable(String),
    `employee_job_type` Nullable(String),
    `ezetap_id` Nullable(String),
    `fc_code` Nullable(String),
    `float_cash` Nullable(String),
    `geo_coded_shipment_count` Nullable(Int32),
    `group_crates_count` Nullable(Int32),
    `i_created_date` Nullable(Int32),
    `i_created_time` Nullable(Int32),
    `i_km_correction_date` Nullable(Int32),
    `i_km_correction_time` Nullable(Int32),
    `is_da_personal_device` Nullable(String),
    `is_drs_printed` Nullable(String),
    `is_vehicle_mapped_via_web` Nullable(Bool),
    `i_trip_closed_date` Nullable(Int32),
    `i_trip_closed_time` Nullable(Int32),
    `i_trip_started_date` Nullable(Int32),
    `i_trip_started_time` Nullable(Int32),
    `i_updated_date` Nullable(Int32),
    `i_updated_time` Nullable(Int32),
    `km_correction_date` Nullable(String),
    `km_correction_time` Nullable(String),
    `km_updated_by` Nullable(String),
    `last_updated_date` Nullable(String),
    `last_updated_time` Nullable(String),
    `mobile_id` Nullable(String),
    `next_seal_no` Nullable(String),
    `open_km` Nullable(Int32),
    `percent_delivered` Nullable(String),
    `percent_deposited` Nullable(String),
    `percent_pick_started` Nullable(String),
    `percent_shipped` Nullable(String),
    `pup_code` Nullable(String),
    `remark_for_transport` Nullable(String),
    `route_name` Nullable(String),
    `seal_no` Nullable(String),
    `sub_cluster` Nullable(String),
    `time_of_first_delivery` Nullable(String),
    `transporter_name` Nullable(String),
    `trip_is_force_loaded` Nullable(String),
    `trip_mode` Nullable(String),
    `trip_slot_date` Nullable(String),
    `trip_slot_time` Nullable(String),
    `trip_start_date` Nullable(String),
    `trip_start_time` Nullable(String),
    `trip_status` Nullable(String),
    `trip_status_code` Nullable(String),
    `trip_total_crates` Nullable(Int32),
    `trip_total_orders` Nullable(Int32),
    `trip_type` Nullable(String),
    `vehicle_capacity` Nullable(String),
    `vehicle_id` Nullable(String),
    `vehicle_no` Nullable(String),
    `vehicle_type` Nullable(String),
    `log_date` Nullable(Date),
    `trip_total_shipments` Nullable(Int32),
    `trip_created_timestamp` Nullable(DateTime),
    `employee_user_id` Nullable(String),
    `employee_id` Nullable(String),
    `event_ts` DateTime,
    `updated_ts` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(event_ts)
ORDER BY trip_id
SETTINGS index_granularity = 8192;

-- silver.sz_vehicle (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_vehicle
(
    `vehicle_id` String,
    `vehicle_type` Nullable(String),
    `fc_codes` Nullable(String),
    `is_active` Nullable(String),
    `transporter_name` Nullable(String),
    `crate_capacity` Nullable(String),
    `status` Nullable(String),
    `current_trip_id` Nullable(String),
    `city` Nullable(String),
    `created_by` Nullable(String),
    `created_ts` Nullable(String),
    `updated_by` Nullable(String),
    `updated_ts` Nullable(String),
    `driver_name` Nullable(String),
    `driver_mobile_no` Nullable(String),
    `trip_status` Nullable(String),
    `prev_close_km` Nullable(Int32),
    `odometer_reading` Nullable(Int32),
    `state` Nullable(String),
    `event_ts` DateTime('UTC')
)
ENGINE = ReplacingMergeTree(event_ts)
ORDER BY vehicle_id
SETTINGS index_granularity = 8192;

-- silver.sz_vehicle_checkin (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_vehicle_checkin
(
    `id` String,
    `open_km` Nullable(Int32),
    `close_km` Nullable(Int32),
    `report_at_fc_time` Nullable(String),
    `report_at_fc_date` Nullable(String),
    `scanned_by` Nullable(String),
    `fc_code` Nullable(String),
    `vehicle_id` Nullable(String),
    `transporter_name` Nullable(String),
    `updated_ts` DateTime('UTC'),
    `created_ts` Nullable(DateTime('UTC')),
    `vehicle_type` Nullable(String),
    `created_date` Nullable(String),
    `created_time` Nullable(String),
    `updated_date` Nullable(String),
    `updated_time` Nullable(String),
    `log_date` Date,
    `check_in_time` Nullable(DateTime('UTC')),
    `resource_type` Nullable(String),
    `event_ts` DateTime('UTC')
)
ENGINE = ReplacingMergeTree(event_ts)
ORDER BY id
SETTINGS index_granularity = 8192;

-- silver.sz_vehicle_productivity (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_vehicle_productivity
(
    `log_date` Date,
    `fc_code` LowCardinality(String),
    `fc_name` LowCardinality(String),
    `vehicle_type` LowCardinality(String),
    `planned_orders` Float32,
    `no_of_vehicles` Int32,
    `trips_count` Int32,
    `trips_per_vehicle_count` Float32,
    `all_vehicle_per_day` Int32,
    `vehicle_per_day_deliveries` Float32,
    `hd_avg_distance_to_customer` Float32,
    `vehicle_checkin_count` Int32,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(created_ts)
PARTITION BY toYYYYMM(log_date)
PRIMARY KEY (log_date, fc_code, vehicle_type)
ORDER BY (log_date, fc_code, vehicle_type)
SETTINGS index_granularity = 8192;

-- silver.sz_vehicle_type (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_vehicle_type
(
    `vehicle_type_id` String,
    `crate_capacity` Nullable(String),
    `is_active` Nullable(String),
    `created_by` Nullable(String),
    `updated_by` Nullable(String),
    `created_ts` Nullable(String),
    `updated_ts` Nullable(String),
    `vehicle_type` Nullable(String),
    `event_ts` DateTime('UTC')
)
ENGINE = ReplacingMergeTree(event_ts)
ORDER BY vehicle_type_id
SETTINGS index_granularity = 8192;

-- silver.sz_wcsreportdump (ReplacingMergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_wcsreportdump
(
    `batch_id` String,
    `event_date` Date,
    `id` String,
    `catentryid` String,
    `classification` String,
    `classification_2` String,
    `invstatus` String,
    `maxquantity` String,
    `name` String,
    `partnumber` String,
    `plantcode` String,
    `activity_time` Int32 DEFAULT 0,
    `created_by` String,
    `created_ts` DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree
PARTITION BY toYYYYMM(event_date)
ORDER BY (batch_id, plantcode, partnumber)
SETTINGS index_granularity = 8192;

-- silver.sz_wfm_ed_status_updates (MergeTree)
CREATE TABLE IF NOT EXISTS silver.sz_wfm_ed_status_updates
(
    `employee_id` String,
    `tripid` Nullable(String),
    `status` LowCardinality(String),
    `status_update_ts` DateTime,
    `delivery_mode` LowCardinality(String),
    `fc_code` String,
    `ed_role` LowCardinality(String),
    `created_ts` DateTime,
    `log_date` Date,
    `status_code` Nullable(Int32)
)
ENGINE = MergeTree
PARTITION BY toYYYYMM(log_date)
ORDER BY (employee_id, log_date, fc_code)
SETTINGS index_granularity = 8192;

-- silver.vehicle_event_errors (MergeTree)
CREATE TABLE IF NOT EXISTS silver.vehicle_event_errors
(
    `entity_id` String,
    `entity_type` String,
    `raw_payload` String,
    `error_type` String,
    `error_message` String,
    `created_at` DateTime DEFAULT now()
)
ENGINE = MergeTree
ORDER BY (entity_id, created_at)
SETTINGS index_granularity = 8192;

-- silver.vehiclecheckin_event_errors (MergeTree)
CREATE TABLE IF NOT EXISTS silver.vehiclecheckin_event_errors
(
    `entity_id` String,
    `entity_type` String,
    `raw_payload` String,
    `error_type` String,
    `error_message` String,
    `created_at` DateTime DEFAULT now()
)
ENGINE = MergeTree
ORDER BY (entity_id, created_at)
SETTINGS index_granularity = 8192;

-- silver.vehicletype_event_errors (MergeTree)
CREATE TABLE IF NOT EXISTS silver.vehicletype_event_errors
(
    `entity_id` String,
    `entity_type` String,
    `raw_payload` String,
    `error_type` String,
    `error_message` String,
    `created_at` DateTime DEFAULT now()
)
ENGINE = MergeTree
ORDER BY (entity_id, created_at)
SETTINGS index_granularity = 8192;

-- ======================================================================
-- Materialized views
-- ======================================================================

-- silver.sz_da_badge_unlock_mv (MaterializedView)
-- CORRECTED: loyality_* -> loyalty_* (silver.sz_employee_badge_history renamed its loyality_* columns to loyalty_*; the view still used the old names)
CREATE MATERIALIZED VIEW IF NOT EXISTS silver.sz_da_badge_unlock_mv TO silver.sz_employee_badge_history
(
    `employee_id` String,
    `employee_user_id` String,
    `fc_code` LowCardinality(String),
    `event_type` String,
    `event_date` DateTime,
    `old_badge` LowCardinality(Nullable(String)),
    `old_badge_level` LowCardinality(Nullable(String)),
    `current_badge` LowCardinality(Nullable(String)),
    `current_badge_level` LowCardinality(Nullable(String)),
    `current_badge_start_date` Nullable(Date),
    `current_badge_end_date` Nullable(Date),
    `next_badge` LowCardinality(Nullable(String)),
    `next_badge_level` LowCardinality(Nullable(String)),
    `tenure_days_completed` Int32,
    `leave_penalty_start_date` Nullable(Date),
    `leave_penalty_end_date` Nullable(Date),
    `leave_penalty_days` Int32,
    `loyalty_star_days` Int32,
    `loyalty_star_count` Int32,
    `locked_badge` LowCardinality(Nullable(String)),
    `locked_badge_level` LowCardinality(Nullable(String)),
    `locked_next_badge` LowCardinality(Nullable(String)),
    `locked_next_badge_level` LowCardinality(Nullable(String)),
    `locked_badge_date` Date,
    `is_badge_locked` UInt8,
    `unlocked_on` Date,
    `created_ts` DateTime,
    `updated_ts` DateTime,
    `is_hr_override` UInt8,
    `is_badge_change` UInt8,
    `is_level_change` UInt8,
    `is_loyalty_star_change` UInt8,
    `current_badge_level_start_date` Nullable(Date),
    `current_badge_level_end_date` Nullable(Date)
)
AS SELECT
    h.employee_id AS employee_id,
    h.employee_user_id AS employee_user_id,
    h.fc_code AS fc_code,
    'BADGE_UNLOCK' AS event_type,
    parseDateTimeBestEffort(trimBoth(JSONExtractString(b.event, 'badgeUnlockDate'))) AS event_date,
    h.old_badge AS old_badge,
    h.old_badge_level AS old_badge_level,
    h.current_badge AS current_badge,
    h.current_badge_level AS current_badge_level,
    h.current_badge_start_date AS current_badge_start_date,
    h.current_badge_end_date AS current_badge_end_date,
    h.next_badge AS next_badge,
    h.next_badge_level AS next_badge_level,
    h.tenure_days_completed AS tenure_days_completed,
    h.leave_penalty_start_date AS leave_penalty_start_date,
    h.leave_penalty_end_date AS leave_penalty_end_date,
    h.leave_penalty_days AS leave_penalty_days,
    h.loyalty_star_days AS loyalty_star_days,
    h.loyalty_star_count AS loyalty_star_count,
    h.current_badge AS locked_badge,
    h.current_badge_level AS locked_badge_level,
    h.next_badge AS locked_next_badge,
    h.next_badge_level AS locked_next_badge_level,
    toDate(parseDateTimeBestEffort(trimBoth(JSONExtractString(b.event, 'badgeUnlockDate')))) AS locked_badge_date,
    0 AS is_badge_locked,
    toDate(parseDateTimeBestEffort(trimBoth(JSONExtractString(b.event, 'badgeUnlockDate')))) AS unlocked_on,
    h.created_ts AS created_ts,
    now() AS updated_ts,
    h.is_hr_override AS is_hr_override,
    h.is_badge_change AS is_badge_change,
    h.is_level_change AS is_level_change,
    h.is_loyalty_star_change AS is_loyalty_star_change,
    h.current_badge_level_start_date AS current_badge_level_start_date,
    h.current_badge_level_end_date AS current_badge_level_end_date
FROM bronze.bz_da_engagement_events AS b
INNER JOIN
(
    SELECT *
    FROM
    (
        SELECT
            *,
            row_number() OVER (PARTITION BY employee_id ORDER BY event_date DESC, created_ts DESC) AS rn
        FROM silver.sz_employee_badge_history
    )
    WHERE rn = 1
) AS h ON trimBoth(JSONExtractString(b.event, 'userId')) = h.employee_user_id
WHERE trimBoth(JSONExtractString(b.context, 'eventType')) = 'DA Badge unlock'
SETTINGS distributed_product_mode = 'global';

-- silver.sz_da_productivity_mv (MaterializedView)
CREATE MATERIALIZED VIEW IF NOT EXISTS silver.sz_da_productivity_mv TO silver.sz_da_productivity
(
    `log_date` Date,
    `fc_code` String,
    `fc_name` String,
    `distinct_das` Int32,
    `distinct_full_time_das` Int32,
    `distinct_part_time_das` Int32,
    `distinct_dcd` Int32,
    `distinct_dpd` Int32,
    `hd_delivered_orders_count` Int32,
    `hd_full_time_delivered_orders_count` Int32,
    `hd_part_time_delivered_orders_count` Int32,
    `hd_dcd_delivered_orders_count` Int32,
    `hd_dpd_delivered_orders_count` Int32,
    `hd_delivered_orders_sales_value` Float32,
    `hd_trip_assigned_to_full_time_das` Int32,
    `hd_trip_assigned_to_part_time_das` Int32,
    `hd_trip_assigned_to_dcd` Int32,
    `hd_trip_assigned_to_dpd` Int32
)
AS SELECT
    toDate(trimBoth(JSONExtractString(event, 'activityDate'))) AS log_date,
    trimBoth(JSONExtractString(event, 'fcCode')) AS fc_code,
    trimBoth(JSONExtractString(event, 'fcName')) AS fc_name,
    toInt32OrZero(trimBoth(JSONExtractString(event, 'distinctDas'))) AS distinct_das,
    toInt32OrZero(trimBoth(JSONExtractString(event, 'distinctFullTimeDas'))) AS distinct_full_time_das,
    toInt32OrZero(trimBoth(JSONExtractString(event, 'distinctPartTimeDas'))) AS distinct_part_time_das,
    toInt32OrZero(trimBoth(JSONExtractString(event, 'distinctDCDDas'))) AS distinct_dcd,
    toInt32OrZero(trimBoth(JSONExtractString(event, 'distinctDPDDas'))) AS distinct_dpd,
    toInt32OrZero(trimBoth(JSONExtractString(event, 'hdDeliveredOrdersCount'))) AS hd_delivered_orders_count,
    toInt32OrZero(trimBoth(JSONExtractString(event, 'hdFullTimeDeliveredOrdersCount'))) AS hd_full_time_delivered_orders_count,
    toInt32OrZero(trimBoth(JSONExtractString(event, 'hdPartTimeDeliveredOrdersCount'))) AS hd_part_time_delivered_orders_count,
    toInt32OrZero(trimBoth(JSONExtractString(event, 'hdDCDDeliveredOrdersCount'))) AS hd_dcd_delivered_orders_count,
    toInt32OrZero(trimBoth(JSONExtractString(event, 'hdDPDDeliveredOrdersCount'))) AS hd_dpd_delivered_orders_count,
    toFloat32OrZero(trimBoth(JSONExtractString(event, 'hdDeliveredOrdersSalesValue'))) AS hd_delivered_orders_sales_value,
    toInt32OrZero(trimBoth(JSONExtractString(event, 'hdTripAssignedToFullTimeDas'))) AS hd_trip_assigned_to_full_time_das,
    toInt32OrZero(trimBoth(JSONExtractString(event, 'hdTripAssignedToPartTimeDas'))) AS hd_trip_assigned_to_part_time_das,
    toInt32OrZero(trimBoth(JSONExtractString(event, 'hdTripAssignedToDCD'))) AS hd_trip_assigned_to_dcd,
    toInt32OrZero(trimBoth(JSONExtractString(event, 'hdTripAssignedToDPD'))) AS hd_trip_assigned_to_dpd
FROM bronze.bz_da_productivity;

-- silver.sz_employee_rewards_mv (MaterializedView)
CREATE MATERIALIZED VIEW IF NOT EXISTS silver.sz_employee_rewards_mv TO silver.sz_employee_rewards
(
    `employee_id` String,
    `employee_user_id` String,
    `fc_code` LowCardinality(String),
    `reward_type` Nullable(String),
    `reward_timestamp` DateTime,
    `reward` String,
    `reward_data` Nullable(String),
    `reward_claim_date` DateTime,
    `badge` LowCardinality(Nullable(String)),
    `created_ts` DateTime
)
AS SELECT
    employee_id AS employee_id,
    employee_user_id AS employee_user_id,
    fc_code AS fc_code,
    multiIf(is_loyalty_star_change = 1, 'LOYALTY_STAR', is_level_change = 1, concat('LEVEL ', toString(current_badge_level)), NULL) AS reward_type,
    created_ts AS reward_timestamp,
    'R&R' AS reward,
    multiIf(is_loyalty_star_change = 1, 'LOYALTY_STAR', toString(current_badge_level)) AS reward_data,
    event_date AS reward_claim_date,
    current_badge AS badge,
    now() AS created_ts
FROM silver.sz_employee_badge_history
WHERE (is_level_change = 1) OR (is_loyalty_star_change = 1)
SETTINGS distributed_product_mode = 'global';

-- silver.sz_enterprise_employee_mv (MaterializedView)
CREATE MATERIALIZED VIEW IF NOT EXISTS silver.sz_enterprise_employee_mv TO silver.sz_employee
(
    `batch_id` Nullable(String),
    `event_date` String,
    `employee_id` String,
    `employee_user_id` Nullable(String),
    `created_by` String,
    `created_ts` DateTime,
    `updated_by` String,
    `updated_ts` DateTime,
    `enterprise_id` String,
    `ramco_id` Nullable(String),
    `joining_date` Nullable(Date),
    `full_name` Nullable(String),
    `dob` Nullable(Date),
    `gender` Nullable(String),
    `fc_code` Nullable(String),
    `city` Nullable(String),
    `state` Nullable(String),
    `old_employee_id` Nullable(String),
    `sub_loc` Nullable(String),
    `job_type` Nullable(String),
    `role` Nullable(String),
    `last_working_date` Nullable(Date),
    `is_active` UInt8,
    `vendor` Nullable(String),
    `is_temporary_user` UInt8,
    `email` Nullable(String),
    `enterprise_fc_code` Nullable(String),
    `enterprise_role` Nullable(String),
    `is_manually_created` UInt8,
    `profile_photo` Nullable(String),
    `contact_number` Nullable(String)
)
AS WITH
    employee AS
    (
        SELECT
            batch_id,
            event_date,
            employee_id,
            employee_user_id,
            created_by,
            created_ts,
            updated_by,
            updated_ts,
            enterprise_id,
            ramco_id,
            joining_date,
            full_name,
            dob,
            gender,
            fc_code,
            city,
            state,
            old_employee_id,
            sub_loc,
            job_type,
            role,
            last_working_date,
            is_active,
            vendor,
            is_temporary_user,
            email,
            enterprise_fc_code,
            enterprise_role,
            is_manually_created,
            profile_photo,
            contact_number
        FROM silver.sz_employee
        FINAL
    ),
    enterprise_employee AS
    (
        SELECT
            JSONExtractString(arrayFilter(x -> (JSONExtractString(x, 'name') = 'employeecode'), JSONExtractArrayRaw(JSONExtractArrayRaw(rows)[1], 'cells'))[1], 'value') AS employeecode,
            nullIf(JSONExtractString(arrayFilter(x -> (JSONExtractString(x, 'name') = 'employeejoiningdate'), JSONExtractArrayRaw(JSONExtractArrayRaw(rows)[1], 'cells'))[1], 'value'), '') AS employeejoiningdate,
            nullIf(JSONExtractString(arrayFilter(x -> (JSONExtractString(x, 'name') = 'firstname'), JSONExtractArrayRaw(JSONExtractArrayRaw(rows)[1], 'cells'))[1], 'value'), '') AS firstname,
            nullIf(JSONExtractString(arrayFilter(x -> (JSONExtractString(x, 'name') = 'lastname'), JSONExtractArrayRaw(JSONExtractArrayRaw(rows)[1], 'cells'))[1], 'value'), '') AS lastname,
            nullIf(JSONExtractString(arrayFilter(x -> (JSONExtractString(x, 'name') = 'employeedateofbirth'), JSONExtractArrayRaw(JSONExtractArrayRaw(rows)[1], 'cells'))[1], 'value'), '') AS employeedateofbirth,
            nullIf(JSONExtractString(arrayFilter(x -> (JSONExtractString(x, 'name') = 'employeegender'), JSONExtractArrayRaw(JSONExtractArrayRaw(rows)[1], 'cells'))[1], 'value'), '') AS employeegender,
            nullIf(JSONExtractString(arrayFilter(x -> (JSONExtractString(x, 'name') = 'fccode'), JSONExtractArrayRaw(JSONExtractArrayRaw(rows)[1], 'cells'))[1], 'value'), '') AS fccode,
            nullIf(JSONExtractString(arrayFilter(x -> (JSONExtractString(x, 'name') = 'employeejobtype'), JSONExtractArrayRaw(JSONExtractArrayRaw(rows)[1], 'cells'))[1], 'value'), '') AS employeejobtype,
            nullIf(JSONExtractString(arrayFilter(x -> (JSONExtractString(x, 'name') = 'employeecity'), JSONExtractArrayRaw(JSONExtractArrayRaw(rows)[1], 'cells'))[1], 'value'), '') AS employeecity,
            nullIf(JSONExtractString(arrayFilter(x -> (JSONExtractString(x, 'name') = 'employeestate'), JSONExtractArrayRaw(JSONExtractArrayRaw(rows)[1], 'cells'))[1], 'value'), '') AS employeestate,
            nullIf(JSONExtractString(arrayFilter(x -> (JSONExtractString(x, 'name') = 'deactivationdate'), JSONExtractArrayRaw(JSONExtractArrayRaw(rows)[1], 'cells'))[1], 'value'), '') AS deactivationdate,
            nullIf(JSONExtractString(arrayFilter(x -> (JSONExtractString(x, 'name') = 'istemporaryuser'), JSONExtractArrayRaw(JSONExtractArrayRaw(rows)[1], 'cells'))[1], 'value'), '') AS istemporaryuser,
            nullIf(JSONExtractString(arrayFilter(x -> (JSONExtractString(x, 'name') = 'loginid'), JSONExtractArrayRaw(JSONExtractArrayRaw(rows)[1], 'cells'))[1], 'value'), '') AS loginid,
            nullIf(JSONExtractString(arrayFilter(x -> (JSONExtractString(x, 'name') = 'employeerole'), JSONExtractArrayRaw(JSONExtractArrayRaw(rows)[1], 'cells'))[1], 'value'), '') AS employeerole,
            nullIf(arrayFirst(r -> (r IN ('dcduser', 'dpduser', 'bcduser', 'tcduser')), arrayFlatten(arrayMap(g -> JSONExtract(g, 'addroles', 'Array(String)'), JSONExtractArrayRaw(ifNull(employeerole, '[]'))))), '') AS deliveryapp_role,
            nullIf(JSONExtractString(arrayFilter(x -> (JSONExtractString(x, 'name') = 'employeevendor'), JSONExtractArrayRaw(JSONExtractArrayRaw(rows)[1], 'cells'))[1], 'value'), '') AS employeevendor,
            nullIf(JSONExtractString(arrayFilter(x -> (JSONExtractString(x, 'name') = 'employeestatus'), JSONExtractArrayRaw(JSONExtractArrayRaw(rows)[1], 'cells'))[1], 'value'), '') AS employeestatus,
            nullIf(JSONExtractString(arrayFilter(x -> (JSONExtractString(x, 'name') = 'isdeliveryboy'), JSONExtractArrayRaw(JSONExtractArrayRaw(rows)[1], 'cells'))[1], 'value'), '') AS isdeliveryboy,
            nullIf(JSONExtractString(arrayFilter(x -> (JSONExtractString(x, 'name') = 'employeeemail'), JSONExtractArrayRaw(JSONExtractArrayRaw(rows)[1], 'cells'))[1], 'value'), '') AS employeeemail,
            nullIf(JSONExtractString(arrayFilter(x -> (JSONExtractString(x, 'name') = 'profilephotofilename'), JSONExtractArrayRaw(JSONExtractArrayRaw(rows)[1], 'cells'))[1], 'value'), '') AS profilephotofilename,
            nullIf(JSONExtractString(arrayFilter(x -> (JSONExtractString(x, 'name') = 'employeeprimarycontact'), JSONExtractArrayRaw(JSONExtractArrayRaw(rows)[1], 'cells'))[1], 'value'), '') AS employeeprimarycontact,
            triggerdate
        FROM bronze.bz_enterprise_employee
    )
SELECT
    coalesce(s.batch_id, NULL) AS batch_id,
    b.triggerdate AS event_date,
    b.employeecode AS employee_id,
    coalesce(b.loginid, nullIf(s.employee_user_id, '')) AS employee_user_id,
    coalesce(nullIf(s.created_by, ''), 'enterprise_cdc') AS created_by,
    coalesce(s.created_ts, now()) AS created_ts,
    'enterprise_cdc' AS updated_by,
    now() AS updated_ts,
    b.employeecode AS enterprise_id,
    multiIf(nullIf(s.ramco_id, '') IS NULL, multiIf(is_manually_created = 1, NULL, b.employeecode), NULL) AS ramco_id,
    coalesce(toDate(parseDateTimeBestEffortOrNull(b.employeejoiningdate)), nullIf(s.joining_date, '1970-01-01')) AS joining_date,
    coalesce(concat(toString(b.firstname), ' ', toString(b.lastname)), nullIf(s.full_name, '')) AS full_name,
    coalesce(toDate(parseDateTimeBestEffortOrNull(b.employeedateofbirth)), nullIf(s.dob, '1970-01-01')) AS dob,
    multiIf(b.employeegender = 'Male', 'M', b.employeegender = 'Female', 'F', coalesce(b.employeegender, nullIf(s.gender, ''))) AS gender,
    coalesce(replaceAll(replaceAll(b.fccode, '[', ''), ']', ''), nullIf(s.fc_code, '')) AS fc_code,
    coalesce(b.employeecity, nullIf(s.city, '')) AS city,
    coalesce(b.employeestate, nullIf(s.state, '')) AS state,
    nullIf(s.old_employee_id, '') AS old_employee_id,
    nullIf(s.sub_loc, '') AS sub_loc,
    multiIf(b.employeejobtype = 'Full Time', 'FT', b.employeejobtype = 'Part Time', 'PT', coalesce(b.employeejobtype, nullIf(s.job_type, ''))) AS job_type,
    multiIf((b.deliveryapp_role IS NOT NULL) AND (b.isdeliveryboy = 'Y'), upper(replaceRegexpOne(b.deliveryapp_role, 'user$', '')), (b.employeejobtype IN ('DCD', 'DPD', 'BCD', 'TCD')) AND (b.isdeliveryboy = 'Y'), b.employeejobtype, coalesce(nullIf(s.role, ''), b.employeerole)) AS role,
    coalesce(toDate(parseDateTimeBestEffortOrNull(b.deactivationdate)), nullIf(s.last_working_date, '1970-01-01')) AS last_working_date,
    if(b.employeestatus = 'true', 1, 0) AS is_active,
    coalesce(b.employeevendor, nullIf(s.vendor, '')) AS vendor,
    coalesce(if(b.istemporaryuser = 'Y', 1, 0), nullIf(s.is_temporary_user, 0)) AS is_temporary_user,
    coalesce(b.employeeemail, nullIf(s.email, '')) AS email,
    coalesce(replaceAll(replaceAll(b.fccode, '[', ''), ']', ''), nullIf(s.enterprise_fc_code, '')) AS enterprise_fc_code,
    coalesce(b.employeerole, nullIf(s.enterprise_role, '')) AS enterprise_role,
    coalesce(if(match(employee_id, '^M'), 1, 0), nullIf(s.is_manually_created, 0)) AS is_manually_created,
    coalesce(b.profilephotofilename, nullIf(s.profile_photo, '')) AS profile_photo,
    coalesce(b.employeeprimarycontact, nullIf(s.contact_number, '')) AS contact_number
FROM enterprise_employee AS b
LEFT JOIN employee AS s ON b.employeecode = s.employee_id
WHERE (b.employeecode IS NOT NULL) AND (b.employeecode != '');

-- silver.sz_resource_productivity_pc_mv (MaterializedView)
CREATE MATERIALIZED VIEW IF NOT EXISTS silver.sz_resource_productivity_pc_mv TO silver.sz_resource_productivity_pc
(
    `fc_code` String,
    `month_year` Date,
    `category_name` String,
    `label` String,
    `da_full_time` Int32,
    `da_part_time` Int32,
    `shoppers_full_time` Int32,
    `shoppers_part_time` Int32,
    `refiller_full_time` Int32,
    `refiller_part_time` Int32,
    `last_mile_loader_full_time` Int32,
    `last_mile_loader_part_time` Int32,
    `vehicle` Int32,
    `dcd` Int32,
    `dpd` UInt8,
    `category_id` Int8,
    `label_id` Int8
)
AS SELECT
    JSONExtractString(event, 'fcCode') AS fc_code,
    toDate(parseDateTimeBestEffort(concat('01-', JSONExtractString(event, 'monthYear')))) AS month_year,
    JSONExtractString(category, 'categoryName') AS category_name,
    JSONExtractString(data, 'label') AS label,
    if((JSONExtractString(data, 'metadata', 'daFullTime') = '') OR (JSONExtractString(data, 'metadata', 'daFullTime') = 'NA'), 0, toInt32(JSONExtractString(data, 'metadata', 'daFullTime'))) AS da_full_time,
    if((JSONExtractString(data, 'metadata', 'daPartTime') = '') OR (JSONExtractString(data, 'metadata', 'daPartTime') = 'NA'), 0, toInt32(JSONExtractString(data, 'metadata', 'daPartTime'))) AS da_part_time,
    if((JSONExtractString(data, 'metadata', 'shoppersFullTime') = '') OR (JSONExtractString(data, 'metadata', 'shoppersFullTime') = 'NA'), 0, toInt32(JSONExtractString(data, 'metadata', 'shoppersFullTime'))) AS shoppers_full_time,
    if((JSONExtractString(data, 'metadata', 'shoppersPartTime') = '') OR (JSONExtractString(data, 'metadata', 'shoppersPartTime') = 'NA'), 0, toInt32(JSONExtractString(data, 'metadata', 'shoppersPartTime'))) AS shoppers_part_time,
    if((JSONExtractString(data, 'metadata', 'refillerFullTime') = '') OR (JSONExtractString(data, 'metadata', 'refillerFullTime') = 'NA'), 0, toInt32(JSONExtractString(data, 'metadata', 'refillerFullTime'))) AS refiller_full_time,
    if((JSONExtractString(data, 'metadata', 'refillerPartTime') = '') OR (JSONExtractString(data, 'metadata', 'refillerPartTime') = 'NA'), 0, toInt32(JSONExtractString(data, 'metadata', 'refillerPartTime'))) AS refiller_part_time,
    if((JSONExtractString(data, 'metadata', 'lastMileLoaderFullTime') = '') OR (JSONExtractString(data, 'metadata', 'lastMileLoaderFullTime') = 'NA'), 0, toInt32(JSONExtractString(data, 'metadata', 'lastMileLoaderFullTime'))) AS last_mile_loader_full_time,
    if((JSONExtractString(data, 'metadata', 'lastMileLoaderPartTime') = '') OR (JSONExtractString(data, 'metadata', 'lastMileLoaderPartTime') = 'NA'), 0, toInt32(JSONExtractString(data, 'metadata', 'lastMileLoaderPartTime'))) AS last_mile_loader_part_time,
    if((JSONExtractString(data, 'metadata', 'vehicle') = '') OR (JSONExtractString(data, 'metadata', 'vehicle') = 'NA'), 0, toInt32(JSONExtractString(data, 'metadata', 'vehicle'))) AS vehicle,
    if((JSONExtractString(data, 'metadata', 'dcd') = '') OR (JSONExtractString(data, 'metadata', 'dcd') = 'NA'), 0, toInt32(JSONExtractString(data, 'metadata', 'dcd'))) AS dcd,
    0 AS dpd,
    toInt8(JSONExtractString(category, 'categoryId')) AS category_id,
    toInt8(JSONExtractString(data, 'labelId')) AS label_id
FROM bronze.bz_resource_productivity_pc
ARRAY JOIN JSONExtractArrayRaw(event, 'categories') AS category
ARRAY JOIN JSONExtractArrayRaw(category, 'data') AS data;
