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

// ---------------------------------------------------------------------------
// Single place where closing stock is calculated.
// - tin / tout = Transfer IN / Transfer OUT (hidden Int fields on SSR Product Detail).
//   Closing = Opening + Purchase + T.IN - T.OUT - Return - Sale - Bonus
// - Kuch PDFs (Sahiwal / Thatta / Okara / Muslim / Karachi / DIK / Mingora ...) mein "sale"
//   pehle hi NET sale hoti hai (return pehle se minus ho chuka hota hai). Aisi rows ke liye
//   return dobara minus nahi karna chahiye. Server in rows par sale_is_net = true bhejta hai.
// ---------------------------------------------------------------------------
function calc_closing(row) {
	const total = (row.opening_stock || 0) + (row.purchase || 0)
		+ (row.tin || 0) - (row.tout || 0);
	const ret = row.sale_is_net ? 0 : (row.return || 0);
	return total - ret - (row.sale || 0) - (row.bonus || 0);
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
					for (let index = 0; index < len; index++) {
						let element = info[index];
						var child = cur_frm.add_child("selling_product");
						// flag PEHLE set karein (values set hone se pehle), taake neeche ke
						// opening/purchase/sale/bonus handlers sahi closing nikalen
						child.sale_is_net = element.sale_is_net ? 1 : 0;
						// Transfer IN / OUT bhi values se pehle set karein (hidden fields tin / tout)
						child.tin = parseFloat(element.tin) || 0;
						child.tout = parseFloat(element.tout) || 0;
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
						frappe.model.set_value(child.doctype, child.name, "opening_stock", parseFloat(element.opening_stock))
						frappe.model.set_value(child.doctype, child.name, "purchase", parseFloat(element.purchase))
						frappe.model.set_value(child.doctype, child.name, "return", parseFloat(element.return))
						frappe.model.set_value(child.doctype, child.name, "sale", parseFloat(element.sale))
						frappe.model.set_value(child.doctype, child.name, "bonus", parseFloat(element.bonus))
						cur_frm.refresh_field("selling_product")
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
		let row = locals[cdt][cdn];
		frappe.model.set_value(cdt, cdn, 'total', (row.opening_stock || 0) + (row.purchase || 0));
		frappe.model.set_value(cdt, cdn, 'closing_stock', calc_closing(row));
	},
	purchase: function (frm, cdt, cdn) {
		let row = locals[cdt][cdn];
		frappe.model.set_value(cdt, cdn, 'total', (row.opening_stock || 0) + (row.purchase || 0));
		frappe.model.set_value(cdt, cdn, 'closing_stock', calc_closing(row));
	},
	return: function (frm, cdt, cdn) {
		let row = locals[cdt][cdn];
		if (!row.return) {
			frappe.model.set_value(cdt, cdn, 'return', 0)
		}
	},
	sale: function (frm, cdt, cdn) {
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
		let row = locals[cdt][cdn];
		frappe.model.set_value(cdt, cdn, 'closing_stock', calc_closing(row));
	},
	tin: function (frm, cdt, cdn) {
		let row = locals[cdt][cdn];
		frappe.model.set_value(cdt, cdn, 'closing_stock', calc_closing(row));
	},
	tout: function (frm, cdt, cdn) {
		let row = locals[cdt][cdn];
		frappe.model.set_value(cdt, cdn, 'closing_stock', calc_closing(row));
	},
	closing_stock: function (frm, cdt, cdn) {
		let row = locals[cdt][cdn];
		frappe.model.set_value(cdt, cdn, 'closing_value', row.closing_stock * row.trade_price);
		if (row.closing_value) {
			frm.compute_total_stock_value(frm, row);
		}
	}
});


// ---------------------------------------------------------------------------
// Validate
// after_process = true  -> PDF abhi process hui hai (table PDF se hi bani hai,
//                          is liye table vs PDF compare skip hota hai)
// after_process = false -> Validate button, table bhi PDF se compare hoti hai
// ---------------------------------------------------------------------------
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