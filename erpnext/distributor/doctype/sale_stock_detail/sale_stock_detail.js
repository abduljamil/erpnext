// Copyright (c) 2021, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

// ---------------------------------------------------------------------------
// Validate config
// ---------------------------------------------------------------------------
const SSD = {
	pdf: 'file',                // PDF attach field
	city: 'city',               // City field
	territory: 'territory',     // is naam ka field na ho to koi masla nahi
	table: 'selling_product'    // child table
};
const VALIDATE_METHOD = 'erpnext.distributor.doctype.sale_stock_detail.sale_stock_detail.validate_sale_stock';

// Child table ke field ka asli fieldname label se (na mile to fallback)
function field_by_label(label, fallback) {
	const df = (frappe.meta.get_docfields('SSR Product Detail') || [])
		.find(f => (f.label || '').trim().toLowerCase() === label.toLowerCase());
	return df ? df.fieldname : fallback;
}
const adj_field = () => field_by_label('Adjustment', 'adjustment');
const pret_field = () => field_by_label('Purchase Return', 'purchase_return');
const tsale_field = () => field_by_label('Total Sale', 'total_sale');


function fill_peshawar(row) {
	const total = flt(row.opening_stock) + flt(row.purchase) - flt(row[pret_field()]);
	const total_sale = flt(row.sale) - flt(row.return);
	row.total = total;
	row[tsale_field()] = total_sale;
	row.closing_stock = total - total_sale + flt(row[adj_field()]);
	row.value = total_sale * flt(row.trade_price);
	row.closing_value = row.closing_stock * flt(row.trade_price);
}

// Haath se koi value badle to Peshawar row dobara calculate ho
function peshawar_update(frm, cdt, cdn) {
	if (frm.doc.city !== 'Peshawar') { return false; }
	fill_peshawar(locals[cdt][cdn]);
	frm.refresh_field('selling_product');
	frm.compute_total_value_sale(frm);
	frm.compute_total_stock_value(frm);
	return true;
}

function calc_closing(row) {
	const total = (row.opening_stock || 0) + (row.purchase || 0)
		+ (row.tin || 0) - (row.tout || 0);
	const ret = row.sale_is_net ? 0 : (row.return || 0);
	const bonus = row.bonus || 0;
	const adjustment = flt(row[adj_field()]);
	return total + adjustment - ret - (row.sale || 0) - bonus;
}

frappe.ui.form.on('Sale Stock Detail', {
	setup: function (frm) {
		//check duplicate item 
		frm.check_dupilcate_item = function (frm, row) {
			frm.doc.selling_product.forEach(p => {
				if (row.product == '' || row.idx == p.idx) {
					//pass
				} else {
					if (row.product == p.product) {
						row.product = '';
						frappe.throw(__(`${p.product} already exists at row ${p.idx}.`));
						frm.refresh_field('selling_product');
					}
				}
			})
		}
		//set total value sale
		frm.compute_total_value_sale = function (frm, row) {
			let total = 0;
			frm.doc.selling_product.forEach(d => {
				total = total + d.value;
			});
			frm.set_value('total_value', total);
		}
		//set total stock value
		frm.compute_total_stock_value = function (frm, row) {
			let total = 0;
			frm.doc.selling_product.forEach(d => {
				total = total + d.closing_value;
			});
			frm.set_value('total_stock_value', total);
		}
	},
	refresh: function (frm) {
		// Save ho ya na ho, button hamesha nazar aayega
		frm.add_custom_button(__('Validate'), () => run_validate(frm, false)).addClass('btn-primary');
	},
	file: function (frm) {
		cur_frm.clear_table("selling_product");
		cur_frm.refresh_fields();
		if (frm.doc.file) {
			frappe.msgprint({
				title: __('File Upload Successfully.'),
				indicator: 'green',
				message: __('Now, You can click on the proceed button.')
			});
		}
	},
	process_pdf: function (frm) {
		cur_frm.clear_table("selling_product");
		cur_frm.refresh_fields();
		let pdf_file = frm.doc.file;
		let from_date = frm.doc.from;
		let to_date = frm.doc.to;
		if (frm.doc.city) {
			let dist_city = frm.doc.city;
			frappe.call({
				method: "erpnext.distributor.doctype.sale_stock_detail.sale_stock_detail.parse_pdf",
				args: {
					'pdf_file': pdf_file,
					'dist_city': dist_city,
					'from_date': from_date,
					'to_date': to_date,
				},
				callback: function (r) {
					var info = r.message;
					if (!info) { return; }   // server ne error throw kiya (e.g. same dates)
					var len = info.length;
					const adj = adj_field();
					for (let index = 0; index < len; index++) {
						let element = info[index];
						var child = cur_frm.add_child("selling_product");
						// flag PEHLE set karein (values set hone se pehle), taake neeche ke
						// opening/purchase/sale/bonus handlers sahi closing nikalen
						child.sale_is_net = element.sale_is_net ? 1 : 0;
						// Transfer IN / OUT bhi values se pehle set karein (hidden fields tin / tout)
						child.tin = parseFloat(element.tin) || 0;
						child.tout = parseFloat(element.tout) || 0;
						// Adjustment bhi values se pehle, taake closing mein shamil ho
						child[adj] = parseFloat(element.adjustment) || 0;
						if (dist_city === 'Peshawar') {
							// values seedha row mein, taake koi trigger inhein na badle
							frappe.model.set_value(child.doctype, child.name, "code", element.code)
							frappe.model.set_value(child.doctype, child.name, "product_name", element.item_name || element.item)
							const num = v => parseFloat(v) || 0;
							child.trade_price = num(element.trade_price);
							child.opening_stock = num(element.opening_stock);
							child.purchase = num(element.purchase);
							child[pret_field()] = num(element.purchase_return);
							child.sale = num(element.sale);
							child.return = num(element.return);
							child.bonus = num(element.bonus);
							fill_peshawar(child);
							continue;
						}
						// code and product name come from the Item master
						frappe.model.set_value(child.doctype, child.name, "code", element.code)
						frappe.model.set_value(child.doctype, child.name, "product_name", element.item_name || element.item)
						if (dist_city == "Bhakkar" || dist_city == "Faisalabad" || dist_city == "Gujrat" || dist_city == "Mainwali" || dist_city == "Sargodha" || dist_city == "Toba Tek Singh" || dist_city == "Sialkot" || dist_city == "Kasur" || dist_city == "Quetta") {
							frappe.model.set_value(child.doctype, child.name, "trade_price", parseFloat(element.DB_trade_price))
						} else {
							frappe.model.set_value(child.doctype, child.name, "trade_price", parseFloat(element.trade_price))
						}
						frappe.model.set_value(child.doctype, child.name, "tin", child.tin)
						frappe.model.set_value(child.doctype, child.name, "tout", child.tout)
						frappe.model.set_value(child.doctype, child.name, adj, child[adj])
						frappe.model.set_value(child.doctype, child.name, "opening_stock", parseFloat(element.opening_stock))
						frappe.model.set_value(child.doctype, child.name, "purchase", parseFloat(element.purchase))
						frappe.model.set_value(child.doctype, child.name, "return", parseFloat(element.return))
						frappe.model.set_value(child.doctype, child.name, "sale", parseFloat(element.sale))
						frappe.model.set_value(child.doctype, child.name, "bonus", parseFloat(element.bonus))
						cur_frm.refresh_field("selling_product")
					}
					cur_frm.refresh_field("selling_product")
					if (dist_city === 'Peshawar') {
						frm.compute_total_value_sale(frm);
						frm.compute_total_stock_value(frm);
					}
					// PDF process hone ke baad automatic validation
					run_validate(frm, true);
				}
			})

		}
	}
});


frappe.ui.form.on('SSR Product Detail', {
	setup: function (frm) {
		let row = locals[cdt][cdn]
		frm.pass_pdf_parse(frm, row)
	},
	product: function (frm, cdt, cdn) {
		let row = locals[cdt][cdn];
		//frm.check_dupilcate_item(frm,row);
	},
	opening_stock: function (frm, cdt, cdn) {
		if (peshawar_update(frm, cdt, cdn)) { return; }
		let row = locals[cdt][cdn];
		frappe.model.set_value(cdt, cdn, 'total', (row.opening_stock || 0) + (row.purchase || 0));
		frappe.model.set_value(cdt, cdn, 'closing_stock', calc_closing(row));
	},
	purchase: function (frm, cdt, cdn) {
		if (peshawar_update(frm, cdt, cdn)) { return; }
		let row = locals[cdt][cdn];
		frappe.model.set_value(cdt, cdn, 'total', (row.opening_stock || 0) + (row.purchase || 0));
		frappe.model.set_value(cdt, cdn, 'closing_stock', calc_closing(row));
	},
	return: function (frm, cdt, cdn) {
		if (peshawar_update(frm, cdt, cdn)) { return; }
		let row = locals[cdt][cdn];
		if (!row.return) {
			frappe.model.set_value(cdt, cdn, 'return', 0)
		}
	},
	sale: function (frm, cdt, cdn) {
		if (peshawar_update(frm, cdt, cdn)) { return; }
		let row = locals[cdt][cdn];
		if (row.sale) {
			frappe.model.set_value(cdt, cdn, 'value', row.sale * row.trade_price);
		}
		frappe.model.set_value(cdt, cdn, 'closing_stock', calc_closing(row));
		if (row.value) {
			frm.compute_total_value_sale(frm, row);
		}
	},
	bonus: function (frm, cdt, cdn) {
		if (peshawar_update(frm, cdt, cdn)) { return; }
		let row = locals[cdt][cdn];
		frappe.model.set_value(cdt, cdn, 'closing_stock', calc_closing(row));
	},
	tin: function (frm, cdt, cdn) {
		if (peshawar_update(frm, cdt, cdn)) { return; }
		let row = locals[cdt][cdn];
		frappe.model.set_value(cdt, cdn, 'closing_stock', calc_closing(row));
	},
	tout: function (frm, cdt, cdn) {
		if (peshawar_update(frm, cdt, cdn)) { return; }
		let row = locals[cdt][cdn];
		frappe.model.set_value(cdt, cdn, 'closing_stock', calc_closing(row));
	},
	adjustment: function (frm, cdt, cdn) {
		if (peshawar_update(frm, cdt, cdn)) { return; }
		let row = locals[cdt][cdn];
		frappe.model.set_value(cdt, cdn, 'closing_stock', calc_closing(row));
	},
	purchase_return: function (frm, cdt, cdn) {
		peshawar_update(frm, cdt, cdn);
	},
	trade_price: function (frm, cdt, cdn) {
		peshawar_update(frm, cdt, cdn);
	},
	closing_stock: function (frm, cdt, cdn) {
		let row = locals[cdt][cdn];
		frappe.model.set_value(cdt, cdn, 'closing_value', row.closing_stock * row.trade_price);
		if (row.closing_value) {
			frm.compute_total_stock_value(frm, row);
		}
	}
});

function run_validate(frm, after_process) {
	const d = frm.doc;
	if (!d[SSD.pdf] || !d[SSD.city]) {
		frappe.msgprint(__('PDF aur City pehle select karein'));
		return;
	}

	frappe.call({
		method: VALIDATE_METHOD,
		args: {
			pdf_file: d[SSD.pdf],
			dist_city: d[SSD.city],
			doc_territory: d[SSD.territory] || null,
			rows: after_process ? '[]' : JSON.stringify(d[SSD.table] || [])
		},
		freeze: true,
		freeze_message: __('Validating...'),
		callback(r) {
			const res = r.message || {};
			// Minus value sirf information hai (error/warning nahi), chahe Python purana ho
			const issues = (res.issues || []).map(i => i.type === 'Minus value' ? Object.assign({}, i, { level: 'info' }) : i);
			const esc = frappe.utils.escape_html;
			const errs = issues.filter(i => i.level === 'error').length;
			const warns = issues.filter(i => i.level === 'warning').length;
			const infos = issues.filter(i => i.level === 'info').length;

			let html = `<p>PDF rows: <b>${res.rows_pdf}</b> |
				Parsed rows: <b>${res.rows_parsed}</b> |
				<span class="text-danger">Errors: ${errs}</span> |
				<span class="text-warning">Warnings: ${warns}</span> |
				<span class="text-muted">Minus values: ${infos}</span></p>`;

			if (!errs) {
				html += '<p class="text-success"><b>PDF parse successfully, koi error nahi mila.</b></p>';
			}
			if (issues.length) {
				html += `<div style="max-height:60vh;overflow:auto">
					<table class="table table-bordered table-sm">
					<thead><tr><th>#</th><th>Type</th><th>Item</th><th>Detail</th></tr></thead><tbody>`;
				const order = { error: 0, warning: 1, info: 2 };
				issues.sort((a, b) => order[a.level] - order[b.level]);
				issues.forEach(i => {
					const c = i.level === 'error' ? 'red' : (i.level === 'warning' ? 'orange' : 'blue');
					html += `<tr><td>${i.row || ''}</td>
						<td><span class="indicator-pill ${c}">${esc(i.type)}</span></td>
						<td>${esc(i.item || '')}</td>
						<td>${esc(i.message)}</td></tr>`;
				});
				html += '</tbody></table></div>';
			}

			frappe.msgprint({
				title: errs ? __('Validation: Errors Found') : __('PDF Parsed Successfully'),
				message: html,
				wide: true,
				indicator: errs ? 'red' : (warns ? 'orange' : 'green')
			});
		}
	});
}