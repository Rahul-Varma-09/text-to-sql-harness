# Business questions across the warehouse

Questions that each join several of the bronze/silver objects (cube names from
`semantic/cube_model`, tables in brackets where it helps) and answer something an
operations, workforce or commercial lead would act on. Use them to exercise the harness
end to end: L1/L2 answers, the SQL fallback, and the Analyst agent.

**Reading the tags**

- **Objects**: the cubes the answer needs.
- **Path**: `semantic` when every cube hangs off one fact through joins the model already
  declares; `cross-fact` when two facts meet only through a shared dimension (usually
  `fulfilment_centres` or a date), which needs the SQL fallback or the Analyst; `agent` for
  "why" questions that need several queries and a judgement.
- **Insight**: what the answer should tell someone, and what to look for.

> The dev warehouse holds generated rows (about 10.5k), so the numbers it returns are not
> your business. The questions, joins and query shapes are real; point them at the real
> warehouse for real insights.

---

## 1. Delivery performance and customer experience

**1.1** Which fulfilment centres had the lowest home-delivery on-time rate last month, and
what were their average overall service rating and number of customer penalties?
- Objects: `fc_productivity`, `customer_feedback`, `customer_penalties`, `fulfilment_centres`
- Path: cross-fact (three facts meet at `fc_code` + month)
- Insight: whether late delivery is what customers are actually penalising, or whether some
  centres are late but still rated well (and vice versa).

**1.2** By customer city, how does the average service rating compare between shipments that
needed a re-attempt and shipments delivered first time?
- Objects: `shipments` (`re_attempt_count`), `customer_feedback`
- Path: semantic (`customer_feedback` → `shipments`)
- Insight: the cost of a failed first attempt in customer satisfaction, city by city.

**1.3** Do high-complexity pincodes get more early-delivery and customer-complaint penalties
per delivered shipment than low-complexity ones, per centre?
- Objects: `pincode_complexities`, `da_daily_incentives`, `pincode_incentive_rules`, `fulfilment_centres`
- Path: cross-fact
- Insight: whether the complexity bands (and the extra incentive paid for them) match where
  service actually breaks down.

**1.4** Which centres lose the most sales value to short, missing and damaged items, and is
that tied to their out-of-stock percentage on the same days?
- Objects: `fc_scorecards` (in-full misses), `stock_availability`, `fulfilment_centres`
- Path: cross-fact (by `fc_code` + date)
- Insight: whether in-full misses are a stock problem (fix replenishment) or a picking
  problem (fix the floor).

**1.5** For orders in the top-90 delivery-speed report, which trips and vehicle types
deliver slowest from order to door, and what invoice value sits on those trips?
- Objects: `top90_shipments`, `trips`, `vehicles`, `shipments`
- Path: semantic (`top90_shipments` → `trips` → `vehicles`)
- Insight: the value at risk on the slowest routes.

**1.6** How many open past-due shipments does each centre carry against its home-delivery
consumed capacity, week by week?
- Objects: `fc_scorecards` (open shipments), `fc_productivity` (capacity), `fulfilment_centres`
- Path: cross-fact
- Insight: whether backlog comes from overbooking slots or from under-delivery on normal load.

## 2. Workforce, incentives and retention

**2.1** What does each centre pay in delivery-associate incentives per delivered shipment, by
resource type, and how does that compare with shipments delivered per associate?
- Objects: `monthly_da_incentives`, `da_productivity`, `fulfilment_centres`
- Path: cross-fact
- Insight: where incentive spend is buying productivity and where it isn't.

**2.2** Which associates got the most customer-complaint penalties last quarter, and what are
their tenure, current badge level and attendance?
- Objects: `da_daily_incentives`, `employees`, `employee_profiles`, `employee_attendance`
- Path: cross-fact (by `employee_id` / `da_id`)
- Insight: whether complaints cluster in new joiners (a training problem) or in long-tenure
  staff (an engagement problem).

**2.3** Do associates at higher badge levels get better ratings and fewer complaint penalties?
- Objects: `employee_profiles` (`current_badge_level`), `da_ratings`, `da_daily_incentives`, `employee_badges`
- Path: cross-fact
- Insight: whether the badge programme rewards the behaviour customers notice.

**2.4** At which centres did present days fall month on month while shipments per associate
held steady, and which saw both fall?
- Objects: `employee_attendance`, `da_productivity`, `fulfilment_centres`
- Path: cross-fact
- Insight: centres coping with absence through overtime (burnout risk) versus centres where
  absence is already costing deliveries.

**2.5** How does the share of trips given to part-time associates relate to each centre's
on-time rate?
- Objects: `da_productivity`, `fc_productivity`, `fulfilment_centres`
- Path: cross-fact
- Insight: whether leaning on part-timers costs on-time delivery.

**2.6** After each incentive rule change (`effective_from`), did delivered shipments per
associate at that centre rise in the following four weeks compared with the four before?
- Objects: `da_incentive_rules`, `da_daily_incentives`, `fulfilment_centres`
- Path: agent (a before/after comparison per rule change)
- Insight: which incentive changes worked, so they can be rolled out wider.

**2.7** How many associates lost a badge level because of leave penalties, by centre, against
that centre's leave threshold?
- Objects: `employee_badge_history`, `badge_penalty_overrides`, `leave_thresholds`, `fulfilment_centres`
- Path: cross-fact
- Insight: centres where the leave rule is costing loyalty, and how often managers override it.

**2.8** Which associates who left in the last six months had a badge downgrade or a reward
they never claimed in the three months before leaving?
- Objects: `employees` (`leavers`), `employee_badge_history`, `employee_rewards`
- Path: agent
- Insight: early-warning signals for attrition.

**2.9** What share of rostered night shifts does each centre have, and do night-heavy
centres show more late home deliveries?
- Objects: `employee_rosters`, `employee_shifts`, `employees`, `fc_productivity`
- Path: cross-fact
- Insight: whether night-shift staffing is a cause of lateness.

## 3. Fleet, trips and transporters

**3.1** By vehicle type and transporter, how many crates does a trip carry against the
vehicle's crate capacity, and how many trips run under half full?
- Objects: `trips`, `vehicles`, `vehicle_types`, `transporters`
- Path: semantic (`trips` → `vehicles`), plus `vehicle_types` for capacity
- Insight: consolidation opportunities, and transporters charging for half-empty trucks.

**3.2** Which centres and clusters drive the most kilometres per delivered shipment
(`close_km` − `open_km` over `trip_total_shipments`), and which trips are outliers?
- Objects: `trips`, `fulfilment_centres`
- Path: semantic
- Insight: routing waste, and possible odometer misreporting.

**3.3** Which transporters have the longest vehicle turnaround hours and the latest
check-ins against the centre's reporting time?
- Objects: `vehicle_turnaround`, `vehicle_checkins`, `transporters`, `fulfilment_centres`
- Path: cross-fact
- Insight: transporter SLA performance for contract reviews.

**3.4** Which drivers and vehicle types are on the most trips that ended in a customer
shipment penalty?
- Objects: `customer_shipment_penalties`, `trips`, `drivers`, `vehicles`
- Path: semantic (`customer_shipment_penalties` → `trips` → `vehicles`), plus `drivers`
- Insight: where penalties follow a driver rather than an area.

**3.5** Are any drivers with an expired licence still assigned to trips, and with which
transporter?
- Objects: `drivers` (`licence_expiry_date`), `trips`, `vehicles`, `transporters`
- Path: cross-fact
- Insight: a compliance risk to fix today.

**3.6** Which centres load the most short crates, and do the same centres have the most
loading and receiving exceptions on boxes?
- Objects: `fc_scorecards` (short crates), `boxes`, `trips`, `fulfilment_centres`
- Path: cross-fact
- Insight: whether shortages start at the dispatch bay or at the plant.

**3.7** How do planned orders per vehicle, trips per vehicle and average distance to the
customer move together by centre and vehicle type over the last 8 weeks?
- Objects: `vehicle_productivity`, `vehicle_checkins`, `fulfilment_centres`
- Path: cross-fact
- Insight: fleet right-sizing by centre.

## 4. Customers, orders and revenue

**4.1** Which customer segments and cities bring the most lifetime revenue, and where is
their cancellation or return rate rising?
- Objects: `customers`, `orders`
- Path: semantic (`orders` → `customers`)
- Insight: valuable customers at risk.

**4.2** Of customers whose orders went out on a late or re-attempted shipment, how many
ordered again within 30 days, compared with customers whose deliveries went well?
- Objects: `shipments`, `orders`, `customers`
- Path: agent (cohorts built from shipment outcomes)
- Insight: the revenue cost of poor delivery, in retention terms.

**4.3** What share of gross order value goes to discounts, by payment method and customer
segment, and how does average order value differ?
- Objects: `orders`, `customers`
- Path: semantic
- Insight: where discounting buys bigger baskets and where it only gives margin away.

**4.4** For online customers grouped by first-order month, what share were still ordering
3 and 6 months later, by their first fulfilment centre?
- Objects: `online_customers`, `online_orders`, `fulfilment_centres`
- Path: cross-fact (cohort retention)
- Insight: centres whose first delivery experience keeps customers, and those that lose them.

**4.5** Which pincodes have demand (booked home-delivery orders) close to or above the
centre's set capacity, and how much booked value sits in them?
- Objects: `fc_scorecards` (booked orders), `fc_productivity` (capacity), `pincode_complexities`
- Path: cross-fact
- Insight: where to add slots or capacity first.

**4.6** How do home-delivery and pickup-point orders differ in cart value, delivery charges
and repeat rate, by city?
- Objects: `online_orders`, `online_customers`, `fulfilment_centres`
- Path: cross-fact
- Insight: whether to push customers towards pickup points.

## 5. Pricing, assortment and supply

**5.1** For SKUs where DMart's price is above Amazon, JioMart, BigBasket, Blinkit or Zepto,
which categories and cities carry the gap, and how long has it lasted?
- Objects: `competitor_prices`
- Path: semantic (one wide cube, several price measures compared)
- Insight: where prices are uncompetitive and for how long (`opportunity_exists_since_days`).

**5.2** Where could DMart raise its price and still be the cheapest
(`price_can_increase_upto`), and is the article in stock at the centres serving that city?
- Objects: `competitor_prices`, `stock_availability`, `fulfilment_centres`
- Path: cross-fact (by city and article class)
- Insight: margin left on the table.

**5.3** Which articles are shorted most often on orders, and which fixed vendors supply them?
- Objects: `items` (`units_shorted`), `articles`, `item_vendor_mappings`
- Path: cross-fact
- Insight: vendor reliability for the buying team.

**5.4** For stock transfer requests, what is the fill rate from requested to allocated to
packed quantity, by centre and article?
- Objects: `stock_transfer_allocations`, `articles`, `fulfilment_centres`
- Path: semantic
- Insight: where the supply chain under-delivers before orders are even picked.

**5.5** Which purchase orders took longest from document date to goods posting, by plant and
vendor?
- Objects: `purchase_documents` [`sz_me2n`], `material_postings` [`sz_mb51`]
- Path: cross-fact (by purchase order number)
- Insight: slow suppliers that cause stock-outs later.

## 6. The fulfilment flow end to end

**6.1** How does the delay between expected and actual deposit on pick jobs relate to late
home deliveries on the same shipments?
- Objects: `pick_jobs`, `shipments`, `fulfilment_centres`
- Path: semantic (`pick_jobs` → `shipments`)
- Insight: whether lateness starts in the store or on the road.

**6.2** Do centres with higher shopper productivity (items packed per shopper) have fewer
item-missing and pick-short orders?
- Objects: `shopper_productivity`, `fc_scorecards`, `fulfilment_centres`
- Path: cross-fact
- Insight: whether pushing pick speed hurts pick accuracy.

**6.3** For each centre and month, how do planned resources (associates, shoppers, vehicles)
compare with what was actually used, and how did open shipments respond?
- Objects: `resource_plans`, `da_productivity`, `shopper_productivity`, `vehicle_productivity`, `fc_scorecards`
- Path: agent (plan against actuals across four facts)
- Insight: where workforce planning is off, and what the shortfall costs.

**6.4** Which outbound deliveries were received late at the plant, and do they line up with
boxes loaded with exceptions on the same trips?
- Objects: `outbound_deliveries`, `boxes`, `trips`
- Path: cross-fact
- Insight: where the handover between dispatch and plant breaks.

## 7. Data quality and master data

**7.1** Which centres appear in one master table (`sz_fcmaster`, `fc_mapping`, `sz_region`,
`sz_fc_master_da`) but are missing from another?
- Objects: `fulfilment_centres`, `fc_master_records`, `fc_mappings`, `regions`, `fc_tenures`
- Path: cross-fact
- Insight: gaps that make centre-level reports drop rows silently.

**7.2** What vehicle, vehicle-type and check-in event errors came in over the last 30 days,
by error type, and which vehicles cause most of them?
- Objects: `vehicle_event_errors`, `vehicle_type_event_errors`, `vehicle_checkin_event_errors`, `vehicles`
- Path: cross-fact
- Insight: which feeds need fixing at source.

## 8. "Why" questions for the Analyst

These need several queries and a judgement, so they go to the Analyst agent (L3):

- **8.1** Why did home-delivery on-time rate drop at our worst centre last week?
- **8.2** Why are customer-complaint penalties rising in Mumbai while ratings are flat?
- **8.3** Why did incentive spend per delivered shipment go up last month?
- **8.4** Why do part-time associates at some centres deliver more per day than full-timers?
- **8.5** Why did in-full misses jump at the centre with the highest out-of-stock percentage?
