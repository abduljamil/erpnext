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
        {
            "label": _("Voucher #"),
            "fieldname": "voucher_no",
            "fieldtype": "Link",
            "options": "Quotation",
            "width": 140,
        },
        {
            "label": _("Party Name"),
            "fieldname": "party_name",
            "fieldtype": "Data",
            "width": 200,
        },
        {
            "label": _("Station"),
            "fieldname": "station",
            "fieldtype": "Link",
            "options": "Territory",
            "width": 120,
        },
        {"label": _("Date"), "fieldname": "date", "fieldtype": "Date", "width": 100},
        {
            "label": _("Order Month"),
            "fieldname": "order_month",
            "fieldtype": "Data",
            "width": 110,
        },
        {
            "label": _("Order Year"),
            "fieldname": "order_year",
            "fieldtype": "Data",
            "width": 90,
            "disable_total": 1,
        },
        {
            "label": _("Amount"),
            "fieldname": "amount",
            "fieldtype": "Float",
            "precision": 2,
            "width": 120,
        },
        {
            "label": _("Status"),
            "fieldname": "status",
            "fieldtype": "Data",
            "width": 130,
        },
        {"label": _("Team"), "fieldname": "team", "fieldtype": "Data", "width": 150},
    ]

    conditions = ""
    if filters.get("party_name"):
        conditions += " AND q.party_name = %(party_name)s"
    if filters.get("item"):
        conditions += """ AND EXISTS (SELECT 1 FROM `tabQuotation Item` fqi
            WHERE fqi.parent = q.name AND fqi.item_code = %(item)s)"""
    if filters.get("team"):
        conditions += """ AND EXISTS (SELECT 1 FROM `tabQuotation Item` fqi
            INNER JOIN `tabItem` fi ON fi.name = fqi.item_code
            WHERE fqi.parent = q.name AND fi.belong_to = %(team)s)"""

    data = frappe.db.sql(
        """
        SELECT
            q.name AS voucher_no,
            q.customer_name AS party_name,
            q.territory AS station,
            q.transaction_date AS date,
            MONTHNAME(q.transaction_date) AS order_month,
            YEAR(q.transaction_date) AS order_year,
            q.grand_total AS amount,
            CASE WHEN q.status = 'Open' THEN 'Order Processing' ELSE q.status END AS status,
            (SELECT GROUP_CONCAT(DISTINCT i.belong_to SEPARATOR ', ')
             FROM `tabQuotation Item` qi
             INNER JOIN `tabItem` i ON i.name = qi.item_code
             WHERE qi.parent = q.name
                AND IFNULL(i.belong_to, '') != '') AS team
        FROM `tabQuotation` q
        WHERE q.docstatus < 2
            AND IFNULL(q.status, '') != 'Cancelled'
            AND q.quotation_to = 'Customer'
            AND q.transaction_date BETWEEN %(from_date)s AND %(to_date)s
            {conditions}
        ORDER BY q.transaction_date DESC
    """.format(conditions=conditions),
        filters,
        as_dict=True,
    )

    return columns, data


# -------------------------------------------------------------- Sales Order
def get_sales_order_report(filters):
    columns = [
        {
            "label": _("Voucher #"),
            "fieldname": "voucher_no",
            "fieldtype": "Link",
            "options": "Sales Order",
            "width": 140,
        },
        {
            "label": _("Party Name"),
            "fieldname": "party_name",
            "fieldtype": "Link",
            "options": "Customer",
            "width": 200,
        },
        {
            "label": _("Station"),
            "fieldname": "station",
            "fieldtype": "Link",
            "options": "Territory",
            "width": 120,
        },
        {
            "label": _("Order No"),
            "fieldname": "order_no",
            "fieldtype": "Data",
            "width": 110,
            "disable_total": 1,
        },
        {"label": _("Date"), "fieldname": "date", "fieldtype": "Date", "width": 100},
        {
            "label": _("Order Month"),
            "fieldname": "order_month",
            "fieldtype": "Data",
            "width": 110,
        },
        {
            "label": _("Order Year"),
            "fieldname": "order_year",
            "fieldtype": "Data",
            "width": 90,
            "disable_total": 1,
        },
        {
            "label": _("Amount"),
            "fieldname": "amount",
            "fieldtype": "Float",
            "precision": 2,
            "width": 120,
        },
        {
            "label": _("Status"),
            "fieldname": "status",
            "fieldtype": "Data",
            "width": 210,
        },
        {"label": _("Team"), "fieldname": "team", "fieldtype": "Data", "width": 150},
    ]

    conditions = ""
    if filters.get("party_name"):
        conditions += " AND so.customer = %(party_name)s"
    if filters.get("book_sr_no"):
        conditions += " AND so.book_sr_no = %(book_sr_no)s"
    if filters.get("item"):
        conditions += """ AND EXISTS (SELECT 1 FROM `tabSales Order Item` fsoi
            WHERE fsoi.parent = so.name AND fsoi.item_code = %(item)s)"""
    if filters.get("team"):
        conditions += """ AND EXISTS (SELECT 1 FROM `tabSales Order Item` fsoi
            INNER JOIN `tabItem` fi ON fi.name = fsoi.item_code
            WHERE fsoi.parent = so.name AND fi.belong_to = %(team)s)"""

    data = frappe.db.sql(
        """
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
            AND IFNULL(so.status, '') != 'Cancelled'
            AND so.transaction_date BETWEEN %(from_date)s AND %(to_date)s
            {conditions}
        ORDER BY so.transaction_date DESC
    """.format(conditions=conditions),
        filters,
        as_dict=True,
    )

    # Status: order ki DC aur invoice ke hisab se
    # (Draft, Closed, On Hold waise hi rehte hain)
    to_check = [
        row.voucher_no
        for row in data
        if row.status in ("To Deliver and Bill", "To Bill", "To Deliver", "Completed")
    ]
    new_status = get_so_order_status(to_check)
    for row in data:
        if row.voucher_no in new_status:
            row.status = new_status[row.voucher_no]

    return columns, data


def get_so_order_status(so_names):
    """Har Sales Order ki DC aur invoice ki qty dekh kar status.
    Free (zero amount) lines ginti mein nahi aatin."""
    if not so_names:
        return {}

    lines = frappe.db.sql(
        """
        SELECT name, parent, stock_qty
        FROM `tabSales Order Item`
        WHERE parent IN %(orders)s AND amount != 0
    """,
        {"orders": tuple(so_names)},
        as_dict=True,
    )
    if not lines:
        return {}

    keys = tuple(l.name for l in lines)

    delivered = dict(
        frappe.db.sql(
            """
        SELECT dni.so_detail, SUM(dni.stock_qty)
        FROM `tabDelivery Note Item` dni
        INNER JOIN `tabDelivery Note` dn ON dn.name = dni.parent
        WHERE dn.docstatus = 1 AND dni.amount != 0 AND dni.so_detail IN %(keys)s
        GROUP BY dni.so_detail
    """,
            {"keys": keys},
        )
    )
    invoiced = dict(
        frappe.db.sql(
            """
        SELECT sii.so_detail, SUM(sii.stock_qty)
        FROM `tabSales Invoice Item` sii
        INNER JOIN `tabSales Invoice` si ON si.name = sii.parent
        WHERE si.docstatus = 1 AND sii.amount != 0 AND sii.so_detail IN %(keys)s
        GROUP BY sii.so_detail
    """,
            {"keys": keys},
        )
    )

    info = {}
    for l in lines:
        d = info.setdefault(
            l.parent, {"dc_complete": True, "delivered": 0.0, "invoiced": 0.0}
        )
        dq = float(delivered.get(l.name) or 0)
        iq = float(invoiced.get(l.name) or 0)
        if dq + 0.001 < float(l.stock_qty or 0):
            d["dc_complete"] = False
        d["delivered"] += dq
        d["invoiced"] += iq

    result = {}
    for so, d in info.items():
        if not d["dc_complete"]:
            result[so] = "Partial DC & Invoice"
        elif d["invoiced"] + 0.001 >= d["delivered"]:
            result[so] = "Completed"
        elif d["invoiced"] <= 0.001:
            result[so] = "Pending Invoice"
        else:
            result[so] = "Partial Invoice"
    return result


# ----------------------------------------------------------------- Payments
def get_payments_report(filters):
    columns = [
        {
            "label": _("Voucher #"),
            "fieldname": "voucher_no",
            "fieldtype": "Link",
            "options": "Payment Entry",
            "width": 140,
        },
        {
            "label": _("Customer Name"),
            "fieldname": "party_name",
            "fieldtype": "Data",
            "width": 200,
        },
        {
            "label": _("Station"),
            "fieldname": "station",
            "fieldtype": "Link",
            "options": "Territory",
            "width": 120,
        },
        {
            "label": _("Posting Date"),
            "fieldname": "posting_date",
            "fieldtype": "Date",
            "width": 100,
        },
        {
            "label": _("Mode of Payment"),
            "fieldname": "mode_of_payment",
            "fieldtype": "Data",
            "width": 130,
        },
        {"label": _("Team"), "fieldname": "team", "fieldtype": "Data", "width": 120},
        {
            "label": _("Grand Total Order Amount"),
            "fieldname": "grand_total",
            "fieldtype": "Float",
            "precision": 2,
            "width": 150,
        },
        {
            "label": _("Paid Amount"),
            "fieldname": "paid_amount",
            "fieldtype": "Float",
            "precision": 2,
            "width": 120,
        },
        {
            "label": _("Outstanding"),
            "fieldname": "outstanding",
            "fieldtype": "Float",
            "precision": 2,
            "width": 120,
        },
        {
            "label": _("Remarks"),
            "fieldname": "remarks",
            "fieldtype": "Data",
            "width": 200,
        },
        {
            "label": _("Payments Reference #"),
            "fieldname": "reference_no",
            "fieldtype": "Data",
            "width": 150,
        },
        {
            "label": _("Reference Date"),
            "fieldname": "reference_date",
            "fieldtype": "Date",
            "width": 110,
        },
        {
            "label": _("Status"),
            "fieldname": "status",
            "fieldtype": "Data",
            "width": 160,
        },
    ]

    conditions = ""
    if filters.get("party_name"):
        conditions += " AND pe.party = %(party_name)s"
    if filters.get("team"):
        conditions += " AND pe.team = %(team)s"

    data = frappe.db.sql(
        """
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
            pe.workflow_state AS status
        FROM `tabPayment Entry` pe
        LEFT JOIN `tabCustomer` c ON c.name = pe.party
        WHERE pe.docstatus < 2
            AND pe.party_type = 'Customer'
            AND pe.posting_date BETWEEN %(from_date)s AND %(to_date)s
            {conditions}
        ORDER BY pe.posting_date DESC
    """.format(conditions=conditions),
        filters,
        as_dict=True,
    )

    for row in data:
        row["outstanding"] = (row.grand_total or 0) - (row.paid_amount or 0)

    return columns, data


# --------------------------------------------------------- Delivery Challan
# Apni report file mein purana get_delivery_challan_report() is poore code se replace karein.
# get_invoiced_dns() waisa hi rahega.
def get_delivery_challan_report(filters):
    def col(label, fieldname, fieldtype="Data", width=110, **extra):
        return dict(
            label=_(label),
            fieldname=fieldname,
            fieldtype=fieldtype,
            width=width,
            **extra,
        )

    columns = [
        col("Voucher #", "voucher_no", "Link", 140, options="Delivery Note"),
        col("Party Name", "party_name", "Link", 200, options="Customer"),
        col("Station", "station", "Link", 120, options="Territory"),
        col("Date", "date", "Date", 100),
        # col("Sales Order", "sales_order", "Link", 140, options="Sales Order"),
        col("Order No", "order_no",disable_total=1,),
        col("DC No", "dc_no", disable_total=1),
        col("DC Date", "dc_date", "Date", 100),
        col("TR/RR #", "tr_rr_no"),
        col("TR/RR Date", "tr_date", "Date", 100),
        col("Item", "item_name", width=200),
        col("Ordered Qty", "ordered_qty", "int", 100, precision=0),
        col("DC Qty", "qty", "int", 90, precision=0),
        col("Pending Qty", "pending_qty", "int", 100, precision=0),
        # col("Rate", "rate", "Float", 100, precision=2),
        col("Batch #", "batch_no", width=120),
        # col("Total Amount", "total_amount", "Float", 120, precision=2),
        col("Status", "status", width=130),
    ]

    conditions = ""
    if filters.get("party_name"):
        conditions += " AND dn.customer = %(party_name)s"
    if filters.get("book_sr_no"):
        conditions += " AND sd.order_no = %(book_sr_no)s"

    # 1) Filter wali Delivery Notes
    names = {
        r[0]
        for r in frappe.db.sql(
            """
        SELECT dn.name
        FROM `tabDelivery Note` dn
        LEFT JOIN `tabSales Details Table` sd
            ON sd.parent = dn.name AND sd.parenttype = 'Delivery Note'
        WHERE dn.docstatus < 2
            AND IFNULL(dn.status, '') != 'Cancelled'
            AND dn.posting_date BETWEEN %(from_date)s AND %(to_date)s
            {conditions}
    """.format(conditions=conditions),
            filters,
        )
    }
    if not names:
        return columns, []

    # 2) Un ke Sales Orders, aur un orders ki baaqi saari DCs
    so_names = tuple(
        r[0]
        for r in frappe.db.sql(
            """
        SELECT DISTINCT against_sales_order FROM `tabDelivery Note Item`
        WHERE parent IN %(names)s AND IFNULL(against_sales_order, '') != ''
    """,
            {"names": tuple(names)},
        )
    )
    if so_names:
        names.update(
            r[0]
            for r in frappe.db.sql(
                """
            SELECT DISTINCT dn.name
            FROM `tabDelivery Note` dn
            INNER JOIN `tabDelivery Note Item` dni ON dni.parent = dn.name
            WHERE dn.docstatus < 2
                AND IFNULL(dn.status, '') != 'Cancelled'
                AND dni.against_sales_order IN %(orders)s
        """,
                {"orders": so_names},
            )
        )

    # 3) Headers, purani DC pehle
    headers = {}
    for row in frappe.db.sql(
        """
        SELECT
            dn.name AS voucher_no, dn.docstatus AS docstatus,
            dn.customer AS party_name, c.territory AS station,
            dn.posting_date AS date, sd.order_no AS order_no,
            sd.delivery_challan AS dc_no, sd.dc_date AS dc_date,
            sd.tr__rr_no AS tr_rr_no, sd.tr_date AS tr_date,
            dn.grand_total AS total_amount
        FROM `tabDelivery Note` dn
        LEFT JOIN `tabCustomer` c ON c.name = dn.customer
        LEFT JOIN `tabSales Details Table` sd
            ON sd.parent = dn.name AND sd.parenttype = 'Delivery Note'
        WHERE dn.name IN %(names)s
        ORDER BY dn.posting_date, dn.creation, sd.idx
    """,
        {"names": tuple(names)},
        as_dict=True,
    ):
        headers.setdefault(row.voucher_no, row)

    dn_lines = {}
    for l in frappe.db.sql(
        """
        SELECT parent, item_code, item_name, qty, stock_qty, rate, batch_no,
            against_sales_order, so_detail
        FROM `tabDelivery Note Item`
        WHERE parent IN %(names)s
        ORDER BY parent, idx
    """,
        {"names": tuple(names)},
        as_dict=True,
    ):
        dn_lines.setdefault(l.parent, []).append(l)

    so_lines = {}
    if so_names:
        for l in frappe.db.sql(
            """
            SELECT name, parent, item_code, item_name, qty, rate, conversion_factor
            FROM `tabSales Order Item`
            WHERE parent IN %(orders)s
            ORDER BY parent, idx
        """,
            {"orders": so_names},
            as_dict=True,
        ):
            so_lines[l.name] = l

    team_items = None
    if filters.get("team"):
        team_items = set(
            frappe.get_all("Item", filters={"belong_to": filters.team}, pluck="name")
        )

    def wanted(item_code):
        if filters.get("item") and item_code != filters.item:
            return False
        return team_items is None or item_code in team_items

    invoiced_dns = get_invoiced_dns([n for n, h in headers.items() if h.docstatus == 1])

    # 4) Sales Order wise group
    groups = {}
    for name in headers:
        for l in dn_lines.get(name, []):
            groups.setdefault(l.against_sales_order or name, []).append(l)

    # Naye orders pehle
    ordered_groups = sorted(
        groups.items(), key=lambda g: headers[g[1][-1].parent].date, reverse=True
    )

    data = []
    for key, lines in ordered_groups:
        done = {}  # so_detail: ab tak deliver hui stock qty

        # Har item ki ab tak total delivery (sirf submitted DC)
        shown = set()  # jin items ka Ordered Qty dikha diya

        # Har item ki ab tak total delivery (sirf submitted DC)
        total = {}
        for l in lines:
            if headers[l.parent].docstatus == 1:
                total[l.so_detail] = total.get(l.so_detail, 0) + float(l.stock_qty or 0)

        # Har DC mein sirf wahi items jo us DC mein hain
                first_pos = {}
        for i, l in enumerate(lines):
            first_pos.setdefault(l.so_detail or l.item_code, i)

        for l in sorted(lines, key=lambda x: first_pos[x.so_detail or x.item_code]):
            head = headers[l.parent]
            s = so_lines.get(l.so_detail)
            if not wanted(l.item_code):
                continue

            row = frappe._dict(head)
            row.update(
                {
                    "sales_order": l.against_sales_order,
                    "item_name": l.item_name,
                    "qty": l.qty,
                    "rate": l.rate,
                    "batch_no": l.batch_no,
                }
            )

            delivered = 0
            if s:
                delivered = total.get(s.name, 0) / float(s.conversion_factor or 1)
                if s.name not in shown:
                    # pehli row: Ordered aur baaqi Pending
                    shown.add(s.name)
                    row.ordered_qty = s.qty
                    row.pending_qty = max(float(s.qty or 0) - delivered, 0)
                else:
                    # agli DC: sirf DC Qty
                    row.ordered_qty = 0
                    row.pending_qty = 0

            if head.docstatus == 0:
                row.status = "Draft"
            elif s and delivered + 0.001 < float(s.qty or 0):
                row.status = "Partial DC"
            elif l.parent in invoiced_dns:
                row.status = "Invoice Issued"
            else:
                row.status = "Pending Invoice"
            data.append(row)

        in_dc = {l.so_detail for l in lines}
        last = headers[lines[-1].parent]
        for s in so_lines.values():
            if s.parent == key and s.name not in in_dc and wanted(s.item_code):
                data.append(
                    frappe._dict(
                        party_name=last.party_name,
                        station=last.station,
                        order_no=last.order_no,
                        sales_order=key,
                        item_name=s.item_name,
                        ordered_qty=s.qty,
                        qty=0,
                        pending_qty=s.qty,
                        rate=s.rate,
                        status="Pending DC",
                    )
                )
    return columns, data


def get_invoiced_dns(dn_names):
    """Wo Delivery Notes jin ki kam az kam ek submitted Sales Invoice bani ho."""
    if not dn_names:
        return set()

    rows = frappe.db.sql(
        """
        SELECT DISTINCT sii.delivery_note
        FROM `tabSales Invoice Item` sii
        INNER JOIN `tabSales Invoice` si ON si.name = sii.parent
        WHERE si.docstatus = 1 AND sii.delivery_note IN %(names)s
    """,
        {"names": tuple(dn_names)},
    )
    return {r[0] for r in rows}


# ------------------------------------------------------------ Sales Invoice
def get_sales_invoice_report(filters):
    columns = [
        {
            "label": _("Voucher #"),
            "fieldname": "voucher_no",
            "fieldtype": "Link",
            "options": "Sales Invoice",
            "width": 140,
        },
        {
            "label": _("Party Name"),
            "fieldname": "party_name",
            "fieldtype": "Link",
            "options": "Customer",
            "width": 200,
        },
        {
            "label": _("Station"),
            "fieldname": "station",
            "fieldtype": "Link",
            "options": "Territory",
            "width": 120,
        },
        {
            "label": _("Invoice Date"),
            "fieldname": "invoice_date",
            "fieldtype": "Date",
            "width": 100,
        },
        {
            "label": _("Invoice #"),
            "fieldname": "invoice_no",
            "fieldtype": "Data",
            "width": 110,
            "disable_total": 1,
        },
        {"label": _("DC No"), "fieldname": "dc_no", "fieldtype": "Data", "width": 110,"disable_total": 1},
        {
            "label": _("DC Date"),
            "fieldname": "dc_date",
            "fieldtype": "Date",
            "width": 100,
        },
        {
            "label": _("TR/RR #"),
            "fieldname": "tr_rr_no",
            "fieldtype": "Data",
            "width": 110,
        },
        {
            "label": _("TR/RR Date"),
            "fieldname": "tr_date",
            "fieldtype": "Date",
            "width": 100,
        },
        {
            "label": _("Item"),
            "fieldname": "item_name",
            "fieldtype": "Data",
            "width": 200,
        },
        {
            "label": _("Quantity"),
            "fieldname": "qty",
            "fieldtype": "int",
            "precision": 0,
            "width": 90,
        },
        {
            "label": _("Rate"),
            "fieldname": "rate",
            "fieldtype": "Float",
            "precision": 2,
            "width": 100,
        },
        {"label": _("Team"), "fieldname": "team", "fieldtype": "Data", "width": 120},
        {
            "label": _("Batch No"),
            "fieldname": "batch_no",
            "fieldtype": "Data",
            "width": 120,
        },
        {
            "label": _("1% Tax"),
            "fieldname": "tax_1",
            "fieldtype": "Float",
            "precision": 2,
            "width": 110,
        },
        {
            "label": _("0.10% Tax"),
            "fieldname": "tax_01",
            "fieldtype": "Float",
            "precision": 2,
            "width": 110,
        },
        {
            "label": _("Net Amount"),
            "fieldname": "net_amount",
            "fieldtype": "Float",
            "precision": 2,
            "width": 120,
        },
        {
            "label": _("Status"),
            "fieldname": "status",
            "fieldtype": "Data",
            "width": 130,
        },
    ]

    conditions = ""
    if filters.get("party_name"):
        conditions += " AND si.customer = %(party_name)s"
    if filters.get("book_sr_no"):
        conditions += " AND sdt.order_no = %(book_sr_no)s"
    if filters.get("item"):
        conditions += " AND sii.item_code = %(item)s"
    if filters.get("team"):
        conditions += " AND si.team = %(team)s"

    values = dict(filters)
    values["tax_1_account"] = "Add Tax - PCW"  # 1% wala account
    values["tax_01_account"] = "Add Tax 0.1 % - PCW"

    data = frappe.db.sql(
        """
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
    """.format(conditions=conditions),
        values,
        as_dict=True,
    )

    # Same Voucher # ki repeat rows mein header wali columns khali kar do
    # blank_fields = [
    #     "voucher_no",
    #     "party_name",
    #     "station",
    #     "invoice_date",
    #     "invoice_no",
    #     "dc_no",
    #     "dc_date",
    #     "tr_rr_no",
    #     "tr_date",
    #     "status",
    # ]
    # prev_voucher = None
    # for row in data:
    #     current = row.voucher_no
    #     if current == prev_voucher:
    #         for f in blank_fields:
    #             row[f] = None
    #     else:
    #         prev_voucher = current

    return columns, data
