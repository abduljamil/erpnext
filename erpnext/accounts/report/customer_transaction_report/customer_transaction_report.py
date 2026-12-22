import frappe
from frappe import _


def execute(filters=None):
    filters = frappe._dict(filters or {})
    report_type = filters.report_type or "Quotation"

    report_map = {
        "Quotation": get_quotation_report,
        "Sales Order": get_sales_order_report,
        "Payments": get_payments_report,
        "Delivery Challan": get_delivery_challan_report,
        "Sales Invoice": get_sales_invoice_report,
    }

    if report_type not in report_map:
        frappe.msgprint(_("{0} report abhi ready nahi hai").format(report_type))
        return [], []

    return report_map[report_type](filters)


# ---------------------------------------------------------------- Quotation
def get_quotation_report(filters):
    columns = [
        {"label": _("Voucher #"), "fieldname": "voucher_no", "fieldtype": "Link", "options": "Quotation", "width": 140},
        {"label": _("Party Name"), "fieldname": "party_name", "fieldtype": "Data", "width": 200},
        {"label": _("Station"), "fieldname": "station", "fieldtype": "Link", "options": "Territory", "width": 120},
        {"label": _("Date"), "fieldname": "date", "fieldtype": "Date", "width": 100},
        {"label": _("Order Month"), "fieldname": "order_month", "fieldtype": "Data", "width": 110},
        {"label": _("Order Year"), "fieldname": "order_year", "fieldtype": "Int", "width": 90},
        {"label": _("Amount"), "fieldname": "amount", "fieldtype": "Float", "precision": 2, "width": 120},
        {"label": _("Status"), "fieldname": "status", "fieldtype": "Data", "width": 100},
        {"label": _("Team"), "fieldname": "team", "fieldtype": "Data", "width": 150},
    ]

    conditions = ""
    if filters.get("party_name"):
        conditions += " AND q.party_name = %(party_name)s"

    data = frappe.db.sql("""
        SELECT
            q.name AS voucher_no,
            q.customer_name AS party_name,
            q.territory AS station,
            q.transaction_date AS date,
            MONTHNAME(q.transaction_date) AS order_month,
            YEAR(q.transaction_date) AS order_year,
            q.grand_total AS amount,
            q.status AS status,
            (SELECT GROUP_CONCAT(DISTINCT i.belong_to SEPARATOR ', ')
             FROM `tabQuotation Item` qi
             INNER JOIN `tabItem` i ON i.name = qi.item_code
             WHERE qi.parent = q.name
                AND IFNULL(i.belong_to, '') != '') AS team
        FROM `tabQuotation` q
        WHERE q.docstatus < 2
            AND q.status != 'Cancelled'
            AND q.quotation_to = 'Customer'
            AND q.transaction_date BETWEEN %(from_date)s AND %(to_date)s
            {conditions}
        ORDER BY q.transaction_date DESC
    """.format(conditions=conditions), filters, as_dict=True)

    return columns, data


# -------------------------------------------------------------- Sales Order
def get_sales_order_report(filters):
    columns = [
        {"label": _("Voucher #"), "fieldname": "voucher_no", "fieldtype": "Link", "options": "Sales Order", "width": 140},
        {"label": _("Party Name"), "fieldname": "party_name", "fieldtype": "Link", "options": "Customer", "width": 200},
        {"label": _("Station"), "fieldname": "station", "fieldtype": "Link", "options": "Territory", "width": 120},
        {"label": _("Order No"), "fieldname": "order_no", "fieldtype": "Data", "width": 110},
        {"label": _("Date"), "fieldname": "date", "fieldtype": "Date", "width": 100},
        {"label": _("Order Month"), "fieldname": "order_month", "fieldtype": "Data", "width": 110},
        {"label": _("Order Year"), "fieldname": "order_year", "fieldtype": "Int", "width": 90},
        {"label": _("Amount"), "fieldname": "amount", "fieldtype": "Float", "precision": 2, "width": 120},
        {"label": _("Status"), "fieldname": "status", "fieldtype": "Data", "width": 130},
        {"label": _("Team"), "fieldname": "team", "fieldtype": "Data", "width": 150},
    ]

    conditions = ""
    if filters.get("party_name"):
        conditions += " AND so.customer = %(party_name)s"

    data = frappe.db.sql("""
        SELECT
            so.name AS voucher_no,
            so.customer AS party_name,
            so.territory AS station,
            so.book_sr_no AS order_no,
            so.transaction_date AS date,
            MONTHNAME(so.transaction_date) AS order_month,
            YEAR(so.transaction_date) AS order_year,
            so.grand_total AS amount,
            so.status AS status,
            (SELECT GROUP_CONCAT(DISTINCT i.belong_to SEPARATOR ', ')
             FROM `tabSales Order Item` soi
             INNER JOIN `tabItem` i ON i.name = soi.item_code
             WHERE soi.parent = so.name
                AND IFNULL(i.belong_to, '') != '') AS team
        FROM `tabSales Order` so
        WHERE so.docstatus < 2
            AND so.status != 'Cancelled'
            AND so.transaction_date BETWEEN %(from_date)s AND %(to_date)s
            {conditions}
        ORDER BY so.transaction_date DESC
    """.format(conditions=conditions), filters, as_dict=True)

    return columns, data


# ----------------------------------------------------------------- Payments
def get_payments_report(filters):
    columns = [
        {"label": _("Voucher #"), "fieldname": "voucher_no", "fieldtype": "Link", "options": "Payment Entry", "width": 140},
        {"label": _("Customer Name"), "fieldname": "party_name", "fieldtype": "Data", "width": 200},
        {"label": _("Station"), "fieldname": "station", "fieldtype": "Link", "options": "Territory", "width": 120},
        {"label": _("Posting Date"), "fieldname": "posting_date", "fieldtype": "Date", "width": 100},
        {"label": _("Mode of Payment"), "fieldname": "mode_of_payment", "fieldtype": "Data", "width": 130},
        {"label": _("Team"), "fieldname": "team", "fieldtype": "Data", "width": 120},
        {"label": _("Grand Total Order Amount"), "fieldname": "grand_total", "fieldtype": "Float", "precision": 2, "width": 150},
        {"label": _("Paid Amount"), "fieldname": "paid_amount", "fieldtype": "Float", "precision": 2, "width": 120},
        {"label": _("Outstanding"), "fieldname": "outstanding", "fieldtype": "Float", "precision": 2, "width": 120},
        {"label": _("Remarks"), "fieldname": "remarks", "fieldtype": "Data", "width": 200},
        {"label": _("Payments Reference #"), "fieldname": "reference_no", "fieldtype": "Data", "width": 150},
        {"label": _("Reference Date"), "fieldname": "reference_date", "fieldtype": "Date", "width": 110},
        {"label": _("Status"), "fieldname": "status", "fieldtype": "Data", "width": 130},
    ]

    conditions = ""
    if filters.get("party_name"):
        conditions += " AND pe.party = %(party_name)s"

    data = frappe.db.sql("""
        SELECT
            pe.name AS voucher_no,
            pe.party_name AS party_name,
            c.territory AS station,
            pe.posting_date AS posting_date,
            pe.mode_of_payment AS mode_of_payment,
            pe.team AS team,
            (SELECT IFNULL(SUM(so.grand_total), 0)
             FROM `tabSales Order` so
             WHERE so.name IN (
                -- 1) Payment Entry mein seedha Sales Order link
                SELECT per1.reference_name
                FROM `tabPayment Entry Reference` per1
                WHERE per1.parent = pe.name
                    AND per1.reference_doctype = 'Sales Order'
                UNION
                -- 2) Payment Entry mein Sales Invoice link, aur invoice ki Sales Order
                SELECT sii.sales_order
                FROM `tabPayment Entry Reference` per2
                INNER JOIN `tabSales Invoice Item` sii
                    ON sii.parent = per2.reference_name
                WHERE per2.parent = pe.name
                    AND per2.reference_doctype = 'Sales Invoice'
                    AND IFNULL(sii.sales_order, '') != ''
             )
            ) AS grand_total,
            pe.paid_amount AS paid_amount,
            pe.remarks AS remarks,
            pe.reference_no AS reference_no,
            pe.reference_date AS reference_date,
            pe.status AS status
        FROM `tabPayment Entry` pe
        LEFT JOIN `tabCustomer` c ON c.name = pe.party
        WHERE pe.docstatus < 2
            AND IFNULL(pe.status, '') != 'Cancelled'
            AND pe.party_type = 'Customer'
            AND pe.posting_date BETWEEN %(from_date)s AND %(to_date)s
            {conditions}
        ORDER BY pe.posting_date DESC
    """.format(conditions=conditions), filters, as_dict=True)

    for row in data:
        row["outstanding"] = (row.grand_total or 0) - (row.paid_amount or 0)

    return columns, data


# --------------------------------------------------------- Delivery Challan
def get_delivery_challan_report(filters):
    columns = [
        {"label": _("Voucher #"), "fieldname": "voucher_no", "fieldtype": "Link", "options": "Delivery Note", "width": 140},
        {"label": _("Party Name"), "fieldname": "party_name", "fieldtype": "Link", "options": "Customer", "width": 200},
        {"label": _("Station"), "fieldname": "station", "fieldtype": "Link", "options": "Territory", "width": 120},
        {"label": _("Date"), "fieldname": "date", "fieldtype": "Date", "width": 100},
        {"label": _("Order No"), "fieldname": "order_no", "fieldtype": "Data", "width": 110},
        {"label": _("DC No"), "fieldname": "dc_no", "fieldtype": "Data", "width": 110},
        {"label": _("DC Date"), "fieldname": "dc_date", "fieldtype": "Date", "width": 100},
        {"label": _("TR/RR #"), "fieldname": "tr_rr_no", "fieldtype": "Data", "width": 110},
        {"label": _("TR/RR Date"), "fieldname": "tr_date", "fieldtype": "Date", "width": 100},
        {"label": _("Item"), "fieldname": "item_name", "fieldtype": "Data", "width": 200},
        {"label": _("Quantity"), "fieldname": "qty", "fieldtype": "int", "width": 90},
        {"label": _("Rate"), "fieldname": "rate", "fieldtype": "Float", "precision": 2, "width": 100},
        {"label": _("Batch #"), "fieldname": "batch_no", "fieldtype": "Data", "width": 120},
        {"label": _("Total Amount"), "fieldname": "total_amount", "fieldtype": "Float", "precision": 2, "width": 120},
        {"label": _("Status"), "fieldname": "status", "fieldtype": "Data", "width": 110},
    ]

    conditions = ""
    if filters.get("party_name"):
        conditions += " AND dn.customer = %(party_name)s"

    data = frappe.db.sql("""
        SELECT
            dn.name AS voucher_no,
            dn.customer AS party_name,
            c.territory AS station,
            dn.posting_date AS date,
            sd.order_no AS order_no,
            sd.delivery_challan AS dc_no,
            sd.dc_date AS dc_date,
            sd.tr__rr_no AS tr_rr_no,
            sd.tr_date AS tr_date,
            dni.item_name AS item_name,
            dni.qty AS qty,
            dni.rate AS rate,
            dni.batch_no AS batch_no,
            dn.grand_total AS total_amount,
            dn.status AS status
        FROM `tabDelivery Note` dn
        LEFT JOIN `tabCustomer` c ON c.name = dn.customer
        LEFT JOIN `tabSales Details Table` sd
            ON sd.parent = dn.name AND sd.parenttype = 'Delivery Note'
        LEFT JOIN `tabDelivery Note Item` dni ON dni.parent = dn.name
        WHERE dn.docstatus < 2
            AND dn.status != 'Cancelled'
            AND dn.posting_date BETWEEN %(from_date)s AND %(to_date)s
            {conditions}
        ORDER BY dn.posting_date DESC, dn.name, dni.idx
    """.format(conditions=conditions), filters, as_dict=True)

    # ERPNext "billed" amount se nikalta hai, is liye discount farq par
    # "To Bill" reh jata hai. Qty puri invoice ho chuki ho to Completed dikhao.
    to_bill = list({row.voucher_no for row in data if row.status == "To Bill"})
    invoiced = get_fully_invoiced_dns(to_bill)
    for row in data:
        if row.voucher_no in invoiced:
            row.status = "Completed"

    return columns, data


def get_fully_invoiced_dns(dn_names):
    """Wo Delivery Notes jin ki har paid line ki qty submitted invoices mein aa chuki hai.
    Free (zero amount) lines check nahi hoti, ERPNext bhi unhein billing mein nahi ginta."""
    if not dn_names:
        return set()

    items = frappe.db.sql("""
        SELECT name, parent, so_detail, stock_qty
        FROM `tabDelivery Note Item`
        WHERE parent IN %(names)s AND amount > 0
    """, {"names": tuple(dn_names)}, as_dict=True)

    so_details = tuple({i.so_detail for i in items if i.so_detail})
    dn_details = tuple({i.name for i in items if not i.so_detail})
    delivered, invoiced = {}, {}

    if so_details:
        # Ek SO line kai DN mein ja sakti hai, is liye total delivered vs total invoiced
        delivered.update(frappe.db.sql("""
            SELECT dni.so_detail, SUM(dni.stock_qty)
            FROM `tabDelivery Note Item` dni
            INNER JOIN `tabDelivery Note` dn ON dn.name = dni.parent
            WHERE dn.docstatus = 1 AND dni.amount != 0 AND dni.so_detail IN %(keys)s
            GROUP BY dni.so_detail
        """, {"keys": so_details}))
        invoiced.update(frappe.db.sql("""
            SELECT sii.so_detail, SUM(sii.stock_qty)
            FROM `tabSales Invoice Item` sii
            INNER JOIN `tabSales Invoice` si ON si.name = sii.parent
            WHERE si.docstatus = 1 AND sii.amount != 0 AND sii.so_detail IN %(keys)s
            GROUP BY sii.so_detail
        """, {"keys": so_details}))

    if dn_details:
        delivered.update({i.name: i.stock_qty for i in items if not i.so_detail})
        invoiced.update(frappe.db.sql("""
            SELECT sii.dn_detail, SUM(sii.stock_qty)
            FROM `tabSales Invoice Item` sii
            INNER JOIN `tabSales Invoice` si ON si.name = sii.parent
            WHERE si.docstatus = 1 AND sii.amount != 0 AND sii.dn_detail IN %(keys)s
            GROUP BY sii.dn_detail
        """, {"keys": dn_details}))

    checked, pending = set(), set()
    for i in items:
        key = i.so_detail or i.name
        checked.add(i.parent)
        if (invoiced.get(key) or 0) + 0.001 < (delivered.get(key) or 0):
            pending.add(i.parent)

    return checked - pending


# ------------------------------------------------------------ Sales Invoice
def get_sales_invoice_report(filters):
    columns = [
        {"label": _("Voucher #"), "fieldname": "voucher_no", "fieldtype": "Link", "options": "Sales Invoice", "width": 140},
        {"label": _("Party Name"), "fieldname": "party_name", "fieldtype": "Link", "options": "Customer", "width": 200},
        {"label": _("Station"), "fieldname": "station", "fieldtype": "Link", "options": "Territory", "width": 120},
        {"label": _("Invoice Date"), "fieldname": "invoice_date", "fieldtype": "Date", "width": 100},
        {"label": _("Invoice #"), "fieldname": "invoice_no", "fieldtype": "Data", "width": 110},
        {"label": _("DC No"), "fieldname": "dc_no", "fieldtype": "Data", "width": 110},
        {"label": _("DC Date"), "fieldname": "dc_date", "fieldtype": "Date", "width": 100},
        {"label": _("TR/RR #"), "fieldname": "tr_rr_no", "fieldtype": "Data", "width": 110},
        {"label": _("TR/RR Date"), "fieldname": "tr_date", "fieldtype": "Date", "width": 100},
        {"label": _("Item"), "fieldname": "item_name", "fieldtype": "Data", "width": 200},
        {"label": _("Quantity"), "fieldname": "qty", "fieldtype": "int", "width": 90},
        {"label": _("Rate"), "fieldname": "rate", "fieldtype": "Float", "precision": 2, "width": 100},
        {"label": _("Team"), "fieldname": "team", "fieldtype": "Data", "width": 120},
        {"label": _("Batch No"), "fieldname": "batch_no", "fieldtype": "Data", "width": 120},
        {"label": _("1% Tax"), "fieldname": "tax_1", "fieldtype": "Float", "precision": 2, "width": 110},
        {"label": _("0.10% Tax"), "fieldname": "tax_01", "fieldtype": "Float", "precision": 2, "width": 110},
        {"label": _("Net Amount"), "fieldname": "net_amount", "fieldtype": "Float", "precision": 2, "width": 120},
        {"label": _("Status"), "fieldname": "status", "fieldtype": "Data", "width": 130},
    ]

    conditions = ""
    if filters.get("party_name"):
        conditions += " AND si.customer = %(party_name)s"

    values = dict(filters)
    values["tax_1_account"] = "Add Tax - PCW"        # 1% wala account (screenshot ke mutabiq)
    values["tax_01_account"] = "Add Tax 0.1 % - PCW"

    data = frappe.db.sql("""
        SELECT
            si.name AS voucher_no,
            si.customer AS party_name,
            si.territory AS station,
            si.posting_date AS invoice_date,
            si.invoice_no AS invoice_no,
            sdt.delivery_challan AS dc_no,
            sdt.dc_date AS dc_date,
            sdt.tr__rr_no AS tr_rr_no,
            sdt.tr_date AS tr_date,
            sii.item_name AS item_name,
            sii.qty AS qty,
            sii.rate AS rate,
            si.team AS team,
            sii.batch_no AS batch_no,
            (SELECT IFNULL(SUM(stc.base_tax_amount), 0)
             FROM `tabSales Taxes and Charges` stc
             WHERE stc.parent = si.name
                AND stc.parenttype = 'Sales Invoice'
                AND stc.account_head = %(tax_1_account)s) AS tax_1,
            (SELECT IFNULL(SUM(stc.base_tax_amount), 0)
             FROM `tabSales Taxes and Charges` stc
             WHERE stc.parent = si.name
                AND stc.parenttype = 'Sales Invoice'
                AND stc.account_head = %(tax_01_account)s) AS tax_01,
            si.grand_total AS net_amount,
            si.status AS status
        FROM `tabSales Invoice` si
        LEFT JOIN `tabSales Details Table` sdt
            ON sdt.parent = si.name AND sdt.parenttype = 'Sales Invoice'
        LEFT JOIN `tabSales Invoice Item` sii ON sii.parent = si.name
        WHERE si.docstatus < 2
            AND IFNULL(si.status, '') != 'Cancelled'
            AND si.posting_date BETWEEN %(from_date)s AND %(to_date)s
            {conditions}
        ORDER BY si.posting_date DESC, si.name, sii.idx
    """.format(conditions=conditions), values, as_dict=True)
    return columns, data
