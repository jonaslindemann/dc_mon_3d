# dc_mon_3d

3D data center monitor. Two packages:

* `dcmodel`: the data model, plain Python with pydantic and no graphics. It covers the inventory (JSON), sensor profiles, live telemetry and the properties the viewer can show.
* `dcviz`: the ivf2 viewer. It reads the model and never changes it.

## Setup

```bash
pip install -e .[test]        # add [viz] for the viewer later
python -m pytest
```

## Viewer

Start it with `start.bat` on Windows or `./start.sh` on Linux and macOS. The script finds the conda environment `ivf2-env` without activating it; set `DCMON_ENV` for another environment name, or `DCMON_PYTHON` to a specific python. Options are passed on, e.g. `start.bat path\to\inventory.json`. After `pip install -e .` the command `dc-mon-3d` does the same.

```bash
python -m dcviz                                   # data/hall_layout.json
python -m dcviz path/to/inventory.json
python -m dcviz --screenshot out.png --view B02:back --ui   # one frame to a PNG, no window
python -m dcviz --screenshot out.png --view E2:front --select srv-0250 --search 10.1.1 --ui
```

Mouse: orbit, pan and zoom with the ivf2 camera. The object under the mouse gets a faint outline, and its name shows in the panel. A click selects a server, rack, cooling unit or fire tube: it gets a yellow outline and the Properties window shows its properties, live telemetry, history plots and raw sensor readings. Values beyond their warn or crit level are coloured. Stale or missing values are grey. A double click moves the camera to the object.

Search in the panel matches names, ids, DNS names, IP and MAC addresses, service tags, serial numbers, asset tags and management addresses, ignoring case. Exact matches come first, then prefixes, then the rest. A click on a result selects it and moves the camera there. The same search is available without the viewer as `dcmodel.search.search(inventory, text)`.

Servers and cooling units are coloured by temperature, with a colour bar at the bottom. The Colour section of the panel (or the C key) switches between:

* Temperature, front to back: each server runs from its front (inlet) through its internal to its back (exhaust) temperature, on one scale (15 to 75 °C)
* Front (inlet), Internal, Back (exhaust): the whole server in one zone's temperature, on a scale for that zone
* Rise front to back: back minus front, how much a server heats the air
* Status: the chassis colours, with maintenance in yellow and offline servers dark
* Property: any numeric, categorical or yes/no property of the registries, for servers, racks (shown on the rack roofs) or cooling units, e.g. CPU load, vendor, warranty, space used or cooling utilisation. Numbers use the colormap over the property's range, categories get a palette and a legend with counts. What the property does not apply to keeps its status colour.

Cooling units show supply air at the front and return air at the back. A rack's roof shows the hottest of its servers at the front, middle and back, so the top view and the overview show where it is hot. Missing or stale values are dark. "Fit the range to the data" replaces the fixed scale with one around the current values, and the colormap can be changed (turbo by default). The value under the mouse is shown in the panel. The logic is in `dcviz.coloring`, which needs no OpenGL.

Alerts come from `dcmodel.alerts.AlertMonitor`, which checks every live numeric property that has a warning or critical level (inlet, internal and exhaust temperatures, fan speed, measured power of budget, supply and return air, cooling utilisation and so on), plus what the BMC flags itself, and raises "No data" for a polled device that stops reporting. A level drops only when the value is clearly below the threshold (hysteresis), and every change is logged. In the viewer a rack gets an amber lamp on top for a warning and a pulsing red one for a critical alert of itself or one of its servers. The Alerts window lists the active alerts (a click selects and shows the device) and the recent events; the property window shows the selected device's alerts and plots the history of every live value with its minimum and maximum. With simulated telemetry `--hotspot F2=13` makes the inlets of a rack warmer, to see alerts.

Keys:

* Esc: clear the selection (quits when nothing is selected)
* O: overview
* T: top view
* F / B: front or back of the selected (or current) rack
* [ / ]: previous or next rack
* C: next colour mode
* A: show or hide the alert list
* P: side panels
* L: labels

Telemetry is simulated by default and polled every 2 s on a background thread (`--poll S`). `--telemetry none` turns it off. `--select ID` starts with a server, rack, cooler or equipment item selected, and `--search TEXT` starts with a search. `--color MODE` (status, temperature, front, internal, back, rise, or a property as `server.cpu_load_pct`, `rack.space_pct`, `cooler.cooling_pct`, `server.extra.cost_center`, ...), `--colormap NAME` and `--fit-range` set the colouring.

The main light casts soft shadows over the room (`--no-shadows`, or the Display section, turns them off). The Light section of the panel sets where the light comes from: a compass direction on the floor plan (0° from plan +y, 90° from plan +x) and a height above the floor, with buttons for the default (305°, 55°) and for light from straight above. `--light AZ,EL` sets it at the start. A fill light comes from the opposite side, lower down, so both sides of the racks keep some light. The floor, the aisle strips, labels, outlines and alert lamps cast none, and ivf2 leaves the glass side panels out by itself.

Edges are smoothed with 8× multisampling. Use `--msaa N` to change it (0 turns it off) and `--fxaa` to add FXAA. The Display section of the panel has the same settings.

In a front or back view, the racks between the camera and the chosen rack are hidden. The panel lists them and has a button to show them again.

`dcviz.layout` and `dcviz.geometry` hold the placement math and the server mesh. They are NumPy only and are tested without OpenGL. Each server is one mesh with colour stations at the front, middle and back, ready for the temperature colouring. Each server node is named with its server id, so a picked node leads back to the model.

## Inventory

Two inventories come with the project:

* `data/hall_layout.json` is the default for the viewer. It follows a machine hall floor plan: rows A to G with 27 server racks, 14 in-row MCS coolers, 382 made-up servers and the four fire extinguisher tubes along the north wall. `tools/make_hall_layout.py` regenerates it; the row geometry it reads from the plan is at the top of that script.
* `data/sample_dc.json` holds 4 racks and 67 servers, and the tests use it. `tools/make_sample_inventory.py` regenerates it.

```bash
python -m dcmodel validate data/sample_dc.json
python -m dcmodel schema data/inventory.schema.json   # JSON Schema for editor completion
```

* A data center contains rooms and racks.
* Each rack holds its servers, placed by `u_position` (the lowest unit, counted from 1) and `height_u`.
* A rack's `kind` is `server` (the default) or `cooling`. A cooling rack is an in-row cooling unit such as an MCS unit. It holds no servers; its `cooling` object gives the model, capacity, set point, status and management interface (SNMP, Modbus or BACnet).
* A room can list `equipment` that is not a rack: fire suppression tubes, pillars, cabinets and the like. Each item has a kind, a cylinder or box shape, a floor position, a size and a height. The viewer draws them; Display → Room equipment hides them.
* Unknown keys are errors. Put free-form values under `extra`; they become selectable properties.
* The loader also rejects overlapping or out-of-range units, duplicate ids, IPs and service tags, and unknown rooms or profiles.

A rack's `position_m` is the centre of its footprint on the floor plan. At `rotation_deg` 0 its front faces +y.

## Telemetry

Sources report sensors under the names the BMC uses. A **sensor profile** maps those names to channels:

* the three zones: `temp_front`, `temp_internal` and `temp_back`
* metrics: `power_w`, `fan_rpm` and `cpu_load_pct`

Telemetry is kept per device, which is a server or a cooling rack. The MCS coolers are Rittal and HP units; HP's are built by Rittal. `cooling_vendor_profiles` maps both vendors to the `rittal-mcs` profile, which reads Rittal's sensor names ("Server-In" for supply air, "Server-Out" for return air, "Water-In", "Water-Out", …). Check those names against an SNMP walk of a real unit. Coolers without a vendor get the `inrow-cooler` profile, which also reads these names.

For coolers the built-in `inrow-cooler` profile maps supply air to `temp_front` and return air to `temp_back`. Its metrics are `cooling_kw`, `fan_pct`, `water_in_c`, `water_out_c`, `valve_pct` and `flow_lpm`.

The built-in profiles are `dell-idrac`, which covers the iDRAC Redfish and ipmitool names, and `generic`. A server can name a profile, or one is chosen by `vendor_profiles`. The inventory file can define more profiles.

`TelemetryStore` keeps the latest readings, the channel values, a bounded history, and staleness (3 × the server's poll interval). Its `version` grows with every change.

`SimulatedSource` produces iDRAC-style readings for servers for now. Each cooler takes its share of its row's server power, and its return air follows those servers' exhaust. It supports per-rack `hotspots` and a `failure_rate`. `Poller` runs any source on a background thread; the UI thread calls `drain(store)`.

To connect real hardware, implement `dcmodel.sources.TelemetrySource.poll()`. The planned sources are `IdracRedfishSource` and `IpmiSource`, both chosen by `server.management.protocol`. The inventory never holds credentials: `management.credentials_ref` names an environment variable or keyring entry.

## Properties

`cooling_registry()` does the same for cooling racks. `rack_registry()` gives server racks their totals: space used (e.g. 39 / 42 U), free units, calculated power (each server's `nominal_power_w`, or one PSU's rating), measured power, both also as a share of the power budget, and the hottest inlet and outlet temperatures. `default_registry(inventory)` lists every property the viewer can show for servers:

* telemetry, identity, network, hardware, placement and lifecycle fields
* the `extra.*` keys found in the inventory

Each property has a kind, unit, colour range, warning and critical levels, and a getter. Numeric, categorical and boolean properties can be used for colouring. Text and date properties are shown in the property window only.

## Milestones

1. Data model, JSON inventory, validation, simulated telemetry and tests: **done**
2. Static ivf2 scene: floor, aisles, racks, servers, labels and camera views: **done**
3. Picking, hover, property window and search: **done**
4. Front, internal and back temperature colouring, colour bar and view modes: **done**
5. Colouring by any property, alerts and history plots: **done**
6. Instancing for large rooms, an offscreen smoke test and real sources (iDRAC, IPMI)
