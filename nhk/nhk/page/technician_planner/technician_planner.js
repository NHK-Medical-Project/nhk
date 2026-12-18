// Technician Planner (V3 ticket 34, prototype): every patient job waiting for a technician as a pin on an
// OpenStreetMap map, so Operations can give nearby patients to one technician in one trip. Pins and
// straight-line km only, never routes. Which jobs, where each patient is, and every assignment come from
// `nhk.api.planner`; this page draws them. Never say "Delivery" here: it is a "Technician visit".

frappe.pages["technician-planner"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("Technician Planner"),
		single_column: true,
	});
	wrapper.technician_planner = new nhk.TechnicianPlanner(page);
};

frappe.pages["technician-planner"].on_page_show = function (wrapper) {
	wrapper.technician_planner && wrapper.technician_planner.resize();
};

frappe.provide("nhk");

nhk.TechnicianPlanner = class TechnicianPlanner {
	// The three kinds, as the server names them, and their pin colours.
	// "To plan" is a draft order (owner, 18 Dec): on the map for planning, never assigned from it.
	static COLOURS = { "Technician visit": "#2563eb", Pickup: "#ea580c", Service: "#16a34a", "To plan": "#0d9488" };
	static TILES = "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
	static ATTRIBUTION =
		'&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank">OpenStreetMap</a> contributors';
	static BANGALORE = [12.9716, 77.5946];

	constructor(page) {
		this.page = page;
		this.jobs = [];
		this.technicians = [];
		this.selected = []; // job ids, in trip order
		this.markers = {};
		this.select_mode = false;

		this.make_filters();
		this.make_actions();
		this.$body = $(`
			<div class="nhk-tp">
				<div class="nhk-tp-map"></div>
				<div class="nhk-tp-side">
					<div class="nhk-tp-card nhk-tp-summary"></div>
					<div class="nhk-tp-card nhk-tp-trip"></div>
					<div class="nhk-tp-card nhk-tp-detail"></div>
					<div class="nhk-tp-card nhk-tp-missing"></div>
				</div>
			</div>`).appendTo(page.main);
		this.bind_side_panel();

		frappe
			.require([
				"assets/frappe/js/lib/leaflet/leaflet.css",
				"assets/frappe/js/lib/leaflet/leaflet.js",
			])
			.then(() => {
				this.make_map();
				this.load();
			});
	}

	// ---- filters and buttons ---------------------------------------------------

	make_filters() {
		const reload = () => this.load();
		this.date_from = this.page.add_field({
			fieldname: "date_from", fieldtype: "Date", label: __("From"),
			default: frappe.datetime.add_days(frappe.datetime.get_today(), -30), change: reload,
		});
		this.date_to = this.page.add_field({
			fieldname: "date_to", fieldtype: "Date", label: __("To"),
			default: frappe.datetime.add_days(frappe.datetime.get_today(), 30), change: reload,
		});
		this.kind = this.page.add_field({
			fieldname: "kind", fieldtype: "Select", label: __("Kind"),
			options: [
				{ value: "", label: __("All kinds") },
				{ value: "Technician visit", label: __("Technician visit") },
				{ value: "Pickup", label: __("Pickup") },
				{ value: "Service", label: __("Service") },
				{ value: "To plan", label: __("To plan (draft orders)") },
			],
			change: reload,
		});
		this.area = this.page.add_field({
			fieldname: "area", fieldtype: "Data", label: __("Area or city"), change: reload,
		});
	}

	filters() {
		const kind = this.kind.get_value();
		return {
			date_from: this.date_from.get_value(),
			date_to: this.date_to.get_value(),
			kinds: kind ? JSON.stringify([kind]) : null,
			area: this.area.get_value() || null,
		};
	}

	make_actions() {
		this.page.set_primary_action(__("Assign technician"), () => this.assign_dialog(), "users");
		this.$select = this.page.add_inner_button(__("Select pins"), () => this.toggle_select_mode());
		this.page.add_inner_button(__("Locate missing"), () => this.locate_missing());
		this.page.add_inner_button(__("Refresh"), () => this.load());
	}

	toggle_select_mode() {
		this.select_mode = !this.select_mode;
		this.$select.toggleClass("nhk-tp-select-on", this.select_mode);
		this.$select.text(this.select_mode ? __("Selecting: click pins") : __("Select pins"));
		this.$body.toggleClass("nhk-tp-picking", this.select_mode);
		this.clear_text_selection();
	}

	// Shift-click and Select pins pick pins, never text (owner, 18 Dec). A Shift+click makes the browser extend the
	// text selection from wherever the last click was to the pin: the mousedown that starts it is cancelled over the
	// map (in the capture phase, before Leaflet sees it; Leaflet's own drag does not need it), any selection left is
	// dropped, and while Shift is held or Select pins is on nothing on the page can be selected. Without Shift, text
	// in popups and the side panel selects as usual. Leaflet's Shift+drag box zoom is off (`boxZoom: false`).
	guard_text_selection() {
		this.$body.find(".nhk-tp-map")[0].addEventListener("mousedown", (e) => {
			if (e.shiftKey || this.select_mode) {
				e.preventDefault();
				this.clear_text_selection();
			}
		}, true);
		const shift = (e) => this.$body.toggleClass("nhk-tp-shift", !!e.shiftKey);
		$(document).off(".nhk_tp").on("keydown.nhk_tp keyup.nhk_tp", shift);
		$(window).off(".nhk_tp").on("blur.nhk_tp", () => this.$body.removeClass("nhk-tp-shift"));
	}

	clear_text_selection() {
		const selection = window.getSelection && window.getSelection();
		selection && selection.rangeCount && selection.removeAllRanges();
	}

	// ---- the map ---------------------------------------------------------------

	make_map() {
		const C = nhk.TechnicianPlanner;
		L.Icon.Default.imagePath = "/assets/frappe/images/leaflet/";
		this.map = L.map(this.$body.find(".nhk-tp-map")[0], { boxZoom: false }).setView(C.BANGALORE, 11);
		L.tileLayer(C.TILES, { maxZoom: 19, attribution: C.ATTRIBUTION }).addTo(this.map);
		L.control.scale({ imperial: false }).addTo(this.map);
		this.pins = L.layerGroup().addTo(this.map);
		this.people = L.layerGroup().addTo(this.map);
		this.line = L.layerGroup().addTo(this.map);
		this.add_legend();
		this.guard_text_selection();
	}

	add_legend() {
		const C = nhk.TechnicianPlanner;
		const legend = L.control({ position: "bottomleft" });
		legend.onAdd = () => {
			const div = L.DomUtil.create("div", "nhk-tp-legend");
			div.innerHTML =
				Object.entries(C.COLOURS)
					.map(([kind, colour]) => `<span class="nhk-tp-dot" style="background:${colour}"></span>${__(kind)}`)
					.join("<br>") +
				`<br><span class="nhk-tp-dot muted" style="background:#555"></span>${__("Already with a technician")}` +
				`<br><span class="nhk-tp-dot approx" style="background:#ddd"></span>${__("Approximate place")}` +
				`<br><b style="background:#111827;color:#fff;padding:0 4px;border-radius:3px">AB</b> ${__("Technician, last seen")}` +
				`<br><b style="background:#7c3aed;color:#fff;padding:0 4px;border-radius:9px">NHK</b> ${__("Office")}` +
				`<br><span class="text-muted">${__("Shift-click or Select pins to plan a trip")}</span>`;
			return div;
		};
		legend.addTo(this.map);
	}

	resize() {
		this.map && this.map.invalidateSize();
	}

	// ---- loading ---------------------------------------------------------------

	load() {
		if (!this.map) return;
		return frappe
			.call({ method: "nhk.api.planner.jobs", args: this.filters() })
			.then((r) => {
				const data = r.message;
				this.jobs = data.jobs;
				this.by_id = Object.fromEntries(this.jobs.map((j) => [j.id, j]));
				this.technicians = data.technicians;
				this.office = data.office;
				this.pickup_reasons = data.pickup_reasons || [];
				this.selected = this.selected.filter((id) => this.by_id[id] && this.by_id[id].lat != null);
				this.draw();
				this.show_locate(data.locate);
				if (["queued", "running"].includes((data.locate || {}).state)) this.poll_locate();
			});
	}

	draw() {
		const C = nhk.TechnicianPlanner;
		this.pins.clearLayers();
		this.people.clearLayers();
		this.markers = {};
		const seen = {};

		for (const job of this.jobs) {
			if (job.lat == null) continue;
			// Patients on one approximate point (one PIN code) are fanned out a little so each can be clicked.
			const key = `${job.lat.toFixed(5)},${job.lng.toFixed(5)}`;
			const n = (seen[key] = (seen[key] || 0) + 1) - 1;
			const angle = n * 2.4;
			const spread = n ? 0.0007 * Math.sqrt(n) : 0;
			const at = [job.lat + spread * Math.cos(angle), job.lng + spread * Math.sin(angle)];
			job._at = at;

			const marker = L.circleMarker(at, this.pin_style(job))
				.bindPopup(() => this.popup(job), { maxWidth: 320 })
				.bindTooltip(frappe.utils.escape_html(job.patient_name || job.sales_order || ""), { direction: "top" });
			marker.on("click", (e) => this.on_pin_click(job, e));
			marker.addTo(this.pins);
			this.markers[job.id] = marker;
		}

		for (const t of this.technicians) {
			if (t.lat == null) continue;
			const initials = (t.technician_name || t.technician_id)
				.split(/\s+/).map((w) => w[0]).join("").slice(0, 3).toUpperCase();
			L.marker([t.lat, t.lng], {
				icon: L.divIcon({ className: "nhk-tp-tech", html: `<div>${frappe.utils.escape_html(initials)}</div>`, iconSize: [26, 20] }),
				zIndexOffset: 500,
			})
				.bindTooltip(`${frappe.utils.escape_html(t.technician_name || t.technician_id)} · ${__("last seen")} ${this.when(t.at)}`)
				.addTo(this.people);
		}

		if (this.office) {
			L.marker([this.office.lat, this.office.lng], {
				icon: L.divIcon({ className: "nhk-tp-office", html: "<div>NHK</div>", iconSize: [30, 30] }),
				zIndexOffset: 1000,
			})
				.bindTooltip(__("NHK office"))
				.addTo(this.people);
		}

		// Open on Bangalore around the office, not on the pins: one bad saved location would pull the view away.
		if (!this.centered) {
			this.map.setView(this.office ? [this.office.lat, this.office.lng] : C.BANGALORE, 11);
			this.centered = true;
		}
		this.render_summary();
		this.render_trip();
		this.render_missing();
	}

	pin_style(job) {
		const colour = nhk.TechnicianPlanner.COLOURS[job.kind] || "#555";
		const picked = this.selected.includes(job.id);
		const waiting = job.state !== "assigned";
		return {
			radius: waiting ? 8 : 6,
			color: picked ? "#111" : job.state === "rejected" ? "#dc2626" : waiting ? "#fff" : colour,
			weight: picked ? 4 : job.state === "rejected" ? 3 : 2,
			opacity: waiting || picked ? 1 : 0.6,
			fillColor: colour,
			fillOpacity: waiting ? 0.9 : 0.3,
			dashArray: job.approximate && !picked ? "3 3" : null,
		};
	}

	restyle() {
		for (const job of this.jobs) {
			const m = this.markers[job.id];
			m && m.setStyle(this.pin_style(job));
		}
	}

	popup(job) {
		const esc = frappe.utils.escape_html;
		const rows = [
			[__("Kind"), esc(__(job.kind)) + (job.category ? " · " + esc(job.category) : "")],
			[__("Status"), esc(job.stage)],
			[job.state === "draft" ? __("Draft order") : __("Order"),
				job.sales_order ? `<a href="/app/sales-order/${encodeURIComponent(job.sales_order)}">${esc(job.sales_order)}</a>` : ""],
			[__("Requested"), esc(job.requested || "")],
			[__("PCC"), esc(job.pcc || "")],
			[__("Visit"), job.visit ? `<a href="/app/technician-visit-entry/${encodeURIComponent(job.visit)}">${esc(job.visit)}</a>` : ""],
			[__("Mobile"), esc(job.mobile || "")],
			// The date the job goes by, and which one it is ("Start date 3 Dec").
			[esc(job.date_label || __("Date")), job.date ? esc(this.short_date(job.date)) : ""],
			[__("Technician"), esc(job.technician_name || "")],
			[__("Location"), job.approximate
				? `<span class="nhk-tp-approx">${__("approximate")}: ${this.precision_label(job.precision)}</span>`
				: this.precision_label(job.precision)],
			[__("Address"), esc(job.address || "").replace(/\n/g, "<br>")],
		].filter(([, value]) => value);
		return `<div class="nhk-tp-popup"><b>${esc(job.patient_name || job.customer || "")}</b>
			${rows.map(([k, v]) => `<div><span class="text-muted">${k}:</span> ${v}</div>`).join("")}</div>`;
	}

	short_date(date) {
		const d = frappe.datetime.str_to_obj(date);
		return d ? `${d.getDate()} ${d.toLocaleString("en", { month: "short" })}${d.getFullYear() !== new Date().getFullYear() ? " " + d.getFullYear() : ""}` : date;
	}

	precision_label(precision) {
		// Where the pin came from, best first (`nhk.api.planner`).
		return {
			gps: __("exact (technician's GPS at an earlier visit)"), exact: __("exact (saved on the patient)"),
			pluscode: __("Plus Code in the address"), link: __("Google Maps link"),
			address: __("address, found on OpenStreetMap"), area: __("locality, found on OpenStreetMap"),
			pincode: __("PIN code centre"), city: __("city centre"),
		}[precision] || precision;
	}

	when(at) {
		return at ? frappe.datetime.prettyDate(at) : __("never");
	}

	// ---- clicking pins ---------------------------------------------------------

	on_pin_click(job, e) {
		const shift = e.originalEvent && e.originalEvent.shiftKey;
		if (this.select_mode || shift) {
			this.markers[job.id].closePopup();
			this.clear_text_selection();
			this.toggle(job.id);
		}
		this.show_detail(job);
	}

	toggle(id) {
		const at = this.selected.indexOf(id);
		if (at >= 0) this.selected.splice(at, 1);
		else this.selected.push(id);
		this.restyle();
		this.render_trip();
	}

	show_detail(job) {
		const esc = frappe.utils.escape_html;
		const $card = this.$body.find(".nhk-tp-detail");
		const picked = this.selected.includes(job.id);
		$card.html(`<h6>${esc(job.patient_name || job.sales_order)}</h6>
			<div class="nhk-tp-muted">${esc(__(job.kind))} · ${esc(job.stage)}${job.approximate ? " · " + __("approximate") : ""}</div>
			<div style="margin:6px 0"><button class="btn btn-xs btn-default" data-action="toggle" data-id="${esc(job.id)}">
				${picked ? __("Remove from trip") : __("Add to trip")}</button></div>
			<div class="nhk-tp-muted">${__("Nearest technicians (straight line from where each was last seen)")}</div>
			<div class="nhk-tp-nearest">${__("Loading...")}</div>`);
		frappe.call({ method: "nhk.api.planner.nearest_technicians", args: { lat: job.lat, lng: job.lng } }).then((r) => {
			const rows = r.message.slice(0, 8);
			$card.find(".nhk-tp-nearest").html(rows.map((t) => `
				<div class="nhk-tp-row"><span>${esc(t.technician_name || t.technician_id)}
					${t.on_duty ? `<span class="indicator-pill green" style="margin-left:4px">${__("On duty")}</span>` : ""}
					<div class="nhk-tp-muted">${__("last seen")} ${this.when(t.at)}</div></span>
				<span class="nhk-tp-km">${t.km == null ? __("no position") : t.km + " km"}</span></div>`).join(""));
			this.nearest_for = { job: job.id, rows: r.message };
		});
	}

	bind_side_panel() {
		this.$body.on("click", "[data-action]", (e) => {
			const $el = $(e.currentTarget);
			const action = $el.attr("data-action");
			const id = $el.attr("data-id");
			if (action === "toggle") {
				this.toggle(id);
				this.show_detail(this.by_id[id]);
			} else if (action === "remove") {
				this.toggle(id);
			} else if (action === "focus") {
				const job = this.by_id[id];
				this.map.setView(job._at, Math.max(this.map.getZoom(), 14));
				this.markers[id].openPopup();
				this.show_detail(job);
			} else if (action === "clear") {
				this.selected = [];
				this.restyle();
				this.render_trip();
			} else if (action === "assign") {
				this.assign_dialog();
			}
		});
	}

	// ---- the side panel --------------------------------------------------------

	render_summary() {
		const count = (f) => this.jobs.filter(f).length;
		const drafts = count((j) => j.state === "draft");
		const waiting = count((j) => j.state === "waiting" || j.state === "rejected");
		const placed = count((j) => j.lat != null);
		const approx = count((j) => j.approximate);
		this.$body.find(".nhk-tp-summary").html(`
			<h6>${__("{0} jobs", [this.jobs.length])}</h6>
			<div class="nhk-tp-muted">${__("{0} waiting for a technician, {1} already with one, {2} draft orders to plan", [waiting, this.jobs.length - waiting - drafts, drafts])}</div>
			<div class="nhk-tp-muted">${__("{0} on the map ({1} approximate), {2} with no location", [placed, approx, this.jobs.length - placed])}</div>
			<div class="nhk-tp-muted nhk-tp-locate"></div>`);
		this.show_locate(this.locate_state);
	}

	render_trip() {
		const esc = frappe.utils.escape_html;
		const $card = this.$body.find(".nhk-tp-trip");
		const stops = this.selected.map((id) => this.by_id[id]).filter(Boolean);
		this.line.clearLayers();
		if (!stops.length) {
			$card.html(`<h6>${__("Trip")}</h6><div class="nhk-tp-muted">
				${__("Shift-click pins, or press Select pins and click them, to group nearby patients for one technician.")}</div>`);
			return;
		}
		const points = stops.map((j) => [j.lat, j.lng]);
		const from_office = this.office ? [[this.office.lat, this.office.lng]] : [];
		// A faint straight line in trip order, to see the group: not a route.
		L.polyline(stops.map((j) => j._at), { color: "#111", weight: 1.5, dashArray: "4 6", opacity: 0.7 }).addTo(this.line);

		$card.html(`<h6>${__("Trip: {0} stops", [stops.length])}</h6><div class="nhk-tp-stops">${__("Loading...")}</div>`);
		frappe.call({ method: "nhk.api.planner.trip", args: { points: JSON.stringify(from_office.concat(points)) } }).then((r) => {
			const legs = r.message.legs.slice(from_office.length ? 1 : 0);
			const first = from_office.length ? r.message.legs[0] : null;
			const between = legs.reduce((a, b) => a + b, 0);
			const html = stops.map((job, i) => {
				const leg = i > 0 ? `<div class="nhk-tp-leg">↓ ${legs[i - 1]} km</div>` : "";
				const muted = job.state === "assigned" ? " muted" : "";
				return `${leg}<div class="nhk-tp-row nhk-tp-stop" data-action="focus" data-id="${esc(job.id)}">
					<span><span class="nhk-tp-dot${muted}" style="background:${nhk.TechnicianPlanner.COLOURS[job.kind]}"></span>
					${i + 1}. ${esc(job.patient_name || job.sales_order)}
					<div class="nhk-tp-muted" style="padding-left:16px">${esc(__(job.kind))} · ${esc(job.stage)}</div></span>
					<span class="nhk-tp-x" data-action="remove" data-id="${esc(job.id)}" title="${__("Remove")}">✕</span></div>`;
			}).join("");
			$card.find(".nhk-tp-stops").html(`${html}
				<div class="nhk-tp-total">${__("Between stops: {0} km", [Math.round(between * 10) / 10])}</div>
				${first != null ? `<div class="nhk-tp-muted">${__("Office to first stop: {0} km. Straight-line km, not road distance.", [first])}</div>` : ""}
				<div style="margin-top:8px; display:flex; gap:6px">
					<button class="btn btn-xs btn-primary" data-action="assign">${__("Assign technician")}</button>
					<button class="btn btn-xs btn-default" data-action="clear">${__("Clear")}</button></div>`);
		});
	}

	render_missing() {
		const esc = frappe.utils.escape_html;
		const missing = this.jobs.filter((j) => j.lat == null);
		const $card = this.$body.find(".nhk-tp-missing");
		$card.html(`<h6>${__("No location ({0})", [missing.length])}</h6>
			<div class="nhk-tp-muted">${__("Not on the map yet. Locate missing looks their address up on OpenStreetMap.")}</div>
			${missing.slice(0, 200).map((j) => `
				<div class="nhk-tp-row"><span>${esc(j.patient_name || j.customer || "")}
					<div class="nhk-tp-muted">${esc(__(j.kind))} · ${j.sales_order ? esc(j.sales_order) : ""}
					· ${esc((j.address || __("no address")).split("\n")[0].slice(0, 60))}</div></span>
				<span class="nhk-tp-muted">${!j.address ? __("no address") : j.needs_lookup ? __("not looked up") : __("not found")}</span></div>`).join("")}`);
	}

	// ---- Locate missing --------------------------------------------------------

	locate_missing() {
		frappe.call({ method: "nhk.api.planner.locate_missing", args: this.filters() }).then((r) => {
			this.show_locate(r.message);
			this.poll_locate();
		});
	}

	poll_locate() {
		clearTimeout(this.poll);
		this.poll = setTimeout(() => {
			frappe.call({ method: "nhk.api.planner.locate_status" }).then((r) => {
				const status = r.message;
				const was = this.locate_state && this.locate_state.located;
				this.show_locate(status);
				if (["queued", "running"].includes(status.state)) {
					if (status.located && status.located !== was && status.located % 10 === 0) this.load();
					this.poll_locate();
				} else {
					this.load();
				}
			});
		}, 2000);
	}

	show_locate(status) {
		this.locate_state = status;
		const $line = this.$body.find(".nhk-tp-locate");
		if (!status || status.state === "idle") return $line.html("");
		const counts = __("{0} of {1} patients checked, {2} located, {3} lookups", [
			status.done || 0, status.jobs || 0, status.located || 0, status.lookups || 0,
		]);
		const label = {
			queued: __("Locate missing: waiting to start"),
			running: __("Locate missing: running"),
			done: __("Locate missing: finished"),
			failed: __("Locate missing: stopped"),
		}[status.state];
		$line.html(`<b>${label}</b>${status.state === "queued" ? "" : " · " + counts}
			${status.stopped_at_cap ? " · " + __("stopped at the per-run cap; run again for more") : ""}
			${status.error ? " · " + frappe.utils.escape_html(status.error) : ""}`);
	}

	// ---- assigning -------------------------------------------------------------

	assign_dialog() {
		const esc = frappe.utils.escape_html;
		const stops = this.selected.map((id) => this.by_id[id]).filter(Boolean);
		if (!stops.length) {
			frappe.msgprint(__("Select the pins to assign first: shift-click them, or press Select pins."));
			return;
		}
		const movable = stops.filter((j) => j.assignable);
		const blocked = stops.filter((j) => !j.assignable);
		const needs_category = movable.some((j) => ["first_technician", "delivery"].includes(j.assign_by));
		const pickups = movable.some((j) => ["pickup", "due_back"].includes(j.assign_by));
		const due_back = movable.some((j) => j.assign_by === "due_back");
		if (!movable.length) {
			frappe.msgprint(blocked.map((j) => `${esc(j.patient_name || j.sales_order)}: ${esc(this.skip_reason(j))}`).join("<br>"));
			return;
		}
		const moving = movable.filter((j) => j.state === "assigned");
		const nearest = this.nearest_for && this.nearest_for.job === stops[0].id
			// The nearest technician on duty, else the nearest with a known position.
			? this.nearest_for.rows.find((t) => t.km != null && t.on_duty) || this.nearest_for.rows.find((t) => t.km != null)
			: null;

		const list = stops.map((j, i) => `<div>${i + 1}. ${esc(j.patient_name || j.sales_order)} · ${esc(__(j.kind))}
			· <span class="text-muted">${esc(j.stage)}</span>${j.assignable ? "" : ` · <b>${esc(this.skip_reason(j))}</b>`}</div>`).join("");

		const dialog = (this.dialog = new frappe.ui.Dialog({
			title: __("Assign {0} jobs to one technician", [movable.length]),
			fields: [
				{ fieldtype: "HTML", fieldname: "jobs", options: `<div class="small" style="margin-bottom:8px">${list}</div>` +
					(moving.length ? `<div class="small text-warning">${__("{0} already with a technician will be moved, as Reassign does.", [moving.length])}</div>` : "") },
				{ fieldtype: "Link", fieldname: "technician_id", label: __("Technician"), options: "Technician Details", reqd: 1,
					default: nearest ? nearest.technician_id : null,
					description: nearest ? __("Nearest to the first stop: {0} ({1} km)", [esc(nearest.technician_name), nearest.km]) : "" },
				{ fieldtype: "Link", fieldname: "technician_category", label: __("Technician Category"), options: "Technician Category",
					reqd: needs_category ? 1 : 0, hidden: needs_category ? 0 : 1,
					description: __("For new orders: it sets what the technician is paid.") },
				{ fieldtype: "Section Break", label: __("Pickups"), hidden: pickups ? 0 : 1 },
				{ fieldtype: "Link", fieldname: "pickup_category", label: __("Pickup Category"), options: "Technician Category",
					description: __("Leave blank to use the category of the order's first technician visit.") },
				{ fieldtype: "Datetime", fieldname: "pickup_date", label: __("Pickup Date"), reqd: pickups ? 1 : 0,
					default: frappe.datetime.add_days(frappe.datetime.get_today(), 1) + " 09:00:00" },
				{ fieldtype: "Select", fieldname: "slot", label: __("Slot"), options: ["Morning", "Afternoon", "Evening"].join("\n"),
					default: "Morning", reqd: pickups ? 1 : 0 },
				// A rental due back is readied for pickup first, as the desk's Ready for Pickup step asks.
				{ fieldtype: "Select", fieldname: "pickup_reason", label: __("Pickup Reason"), hidden: due_back ? 0 : 1,
					options: this.pickup_reasons.join("\n"), default: "Other Reason", reqd: due_back ? 1 : 0,
					description: __("For rentals due back: the order is made Ready for Pickup first, as on the desk.") },
				{ fieldtype: "Small Text", fieldname: "pickup_remark", label: __("Pickup Remark"), hidden: due_back ? 0 : 1,
					default: __("Rental due back") },
			],
			primary_action_label: __("Assign"),
			primary_action: (values) => {
				dialog.hide();
				frappe.call({
					method: "nhk.api.planner.assign",
					args: { job_ids: JSON.stringify(movable.map((j) => j.id)), ...values },
					freeze: true,
					freeze_message: __("Assigning..."),
				}).then((r) => this.show_results(r.message.results, blocked));
			},
		}));
		dialog.show();
	}

	skip_reason(job) {
		return job.state === "draft"
			? __("Skipped: a draft order, for planning only. Submit it in the desk first.")
			: __("Skipped: the technician has arrived. Move it from the desk.");
	}

	show_results(results, blocked) {
		const esc = frappe.utils.escape_html;
		const done = results.filter((r) => r.ok).map((r) => r.id);
		const rows = results.map((r) => {
			const job = this.by_id[r.id] || {};
			return `<tr><td>${r.ok ? "✅" : "❌"}</td><td>${esc(job.patient_name || r.id)}</td><td>${esc(r.message)}</td></tr>`;
		}).concat(blocked.map((j) => `<tr><td>—</td><td>${esc(j.patient_name)}</td><td>${esc(this.skip_reason(j))}</td></tr>`));
		frappe.msgprint({
			title: __("{0} of {1} assigned", [done.length, results.length + blocked.length]),
			message: `<table class="nhk-tp-results">${rows.join("")}</table>`,
			indicator: done.length === results.length && !blocked.length ? "green" : "orange",
		});
		this.selected = this.selected.filter((id) => !done.includes(id));
		this.load();
	}
};
