frappe.query_reports["Customer Transaction Report"] = {
    filters: [
        {
            fieldname: "party_name",
            label: __("Party Name"),
            fieldtype: "Link",
            options: "Customer"
        },
        {
            fieldname: "from_date",
            label: __("From Date"),
            fieldtype: "Date",
            default: frappe.datetime.add_months(frappe.datetime.get_today(), -1),
            reqd: 1
        },
        {
            fieldname: "to_date",
            label: __("To Date"),
            fieldtype: "Date",
            default: frappe.datetime.get_today(),
            reqd: 1
        },
        {
            fieldname: "report_type",
            label: __("Report Type"),
            fieldtype: "Select",
            options: "Quotation\nSales Order\nPayments\nDelivery Challan\nSales Invoice",
            default: "Quotation",
            reqd: 1,
            on_change: function () {
                frappe.query_report.refresh();
            }
        }
    ],

        formatter: function (value, row, column, data, default_formatter) {
        value = default_formatter(value, row, column, data);

        if (column.fieldname !== "status" || !data || !data.status) {
            return value;
        }

        // Common colors: same status = same color, har report mein
        const status_colors = {
            // ---- Common ----
            "Draft":                      { bg: "#dc3545", fg: "#ffffff" },  // red
            "Cancelled":                  { bg: "#fd7e14", fg: "#ffffff" },  // orange
            "Completed":                  { bg: "#28a745", fg: "#ffffff" },  // green
            "Closed":                     { bg: "#6c757d", fg: "#ffffff" },  // grey

            // ---- Quotation ----
            "Open":                       { bg: "#ffc107", fg: "#212529" },  // yellow
            "Ordered":                    { bg: "#28a745", fg: "#ffffff" },  // green
            "Expired":                    { bg: "#6c757d", fg: "#ffffff" },  // grey

            // ---- Sales Order ----
            "To Deliver and Bill":        { bg: "#007bff", fg: "#ffffff" },  // blue
            "To Bill":                    { bg: "#6f42c1", fg: "#ffffff" },  // purple
            "To Deliver":                 { bg: "#e83e8c", fg: "#ffffff" },  // pink
            "On Hold":                    { bg: "#ffc107", fg: "#212529" },  // yellow

            // ---- Payment Entry ----
            "Pending":                    { bg: "#ffc107", fg: "#212529" },  // yellow
            "Approved":                   { bg: "#007bff", fg: "#ffffff" },  // blue
            "Rejected":                   { bg: "#a71d2a", fg: "#ffffff" },  // dark red
            "Approved by Accounts":       { bg: "#28a745", fg: "#ffffff" },  // green
            "Rejected by Accounts":       { bg: "#7b1113", fg: "#ffffff" },  // maroon

            // ---- Delivery Challan ----
            "Return Issued":              { bg: "#795548", fg: "#ffffff" },  // brown

            // ---- Sales Invoice ----
            "Return":                     { bg: "#795548", fg: "#ffffff" },  // brown
            "Credit Note Issued":         { bg: "#17a2b8", fg: "#ffffff" },  // cyan
            "Submitted":                  { bg: "#3f51b5", fg: "#ffffff" },  // indigo
            "Paid":                       { bg: "#28a745", fg: "#ffffff" },  // green
            "Partly Paid":                { bg: "#8bc34a", fg: "#212529" },  // light green
            "Unpaid":                     { bg: "#ffc107", fg: "#212529" },  // yellow
            "Unpaid and Discounted":      { bg: "#b8860b", fg: "#ffffff" },  // dark gold
            "Partly Paid and Discounted": { bg: "#6b8e23", fg: "#ffffff" },  // olive
            "Overdue":                    { bg: "#c2185b", fg: "#ffffff" },  // magenta
            "Overdue and Discounted":     { bg: "#880e4f", fg: "#ffffff" },  // dark magenta
            "Internal Transfer":          { bg: "#607d8b", fg: "#ffffff" }   // blue grey
        };

        const c = status_colors[data.status];
        if (c) {
            value = `<div style="background-color:${c.bg}; color:${c.fg}; margin:-8px -10px; padding:8px 10px; font-weight:600;">${value}</div>`;
        }
        return value;
    }

};