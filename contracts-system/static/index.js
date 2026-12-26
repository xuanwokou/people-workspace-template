'use strict';

const expiryWindow = document.body.dataset.expiryWindow;
const $ = id => document.getElementById(id);
let isLoading = false;

// Display the current date
$("currentDate").textContent = new Date().toLocaleDateString(undefined,
    {
    weekday: "long",
    year: "numeric",
    month: "long",
    day: "numeric"
});

// Update statistics cards
function renderStatistics(data) {
    $("totalEmployees").textContent = data.employees.total;
    $("activeEmployees").textContent = data.employees.active;
    $("inactiveDescription").textContent = data.employees.non_active + " employee(s) in other statuses";
    $("totalContracts").textContent = data.contracts.total;
    $("expiringContracts").textContent = data.contracts.expiring_soon;
    $("expiredContracts").textContent = data.contracts.expired;
    // Personnel document statistics
    $("documentStatCard").hidden = !data.documents;
    if (data.documents) {
        $("totalDocuments").textContent = data.documents.total;
        $("documentDescription").textContent = data.documents.employees_with_documents + " employee(s) with documents";
    } else {
        $("totalDocuments").textContent = "--";
    }
    // Administrator-only statistics
    $("userStatCard").hidden = !data.users;
    if (data.users) {
        $("totalUsers").textContent = data.users.total;
        $("userDescription").textContent = data.users.active + " active account(s)";
    } else {
        $("totalUsers").textContent = "--";
    }
}

// Render employee department chart
function renderDepartmentChart(departments) {
    const container = $("departmentChart");
    container.replaceChildren();
    const entries = Object.entries(departments).sort((a, b) => b[1] - a[1]);
    if (entries.length === 0) {
        container.textContent = "No employee records available.";
        return;
    }
    const maxValue = Math.max(1, ...entries.map(item => item[1]));
    entries.forEach(([department, count]) => {
        const row = document.createElement("div");
        row.className = "department-row";
        const label = document.createElement("div");
        label.className = "department-label";
        const name = document.createElement("span");
        name.textContent = department;
        const value = document.createElement("strong");
        value.textContent = count;
        label.appendChild(name);
        label.appendChild(value);
        const track = document.createElement("div");
        track.className = "bar-track";
        const fill = document.createElement("div");
        fill.className = "bar-fill";
        fill.style.width = (count / maxValue * 100) + "%";
        track.appendChild(fill);
        row.appendChild(label);
        row.appendChild(track);
        container.appendChild(row);
    });
}

// Render contract status donut chart
function renderContractChart(contracts) {
    const donut = $("contractDonut");
    const legend = $("contractLegend");
    legend.replaceChildren();
    const total = contracts.total;
    $("donutTotal").textContent = total;
    let currentAngle = 0;
    const segments = [];
    ContractView.statuses.forEach(({color}, status) => {
        const count = contracts.by_status[status] || 0;
        // Calculate chart segment
        if (count > 0 && total > 0) {
            const endAngle = currentAngle + count / total * 360;
            segments.push(color + " " + currentAngle + "deg " + endAngle + "deg");
            currentAngle = endAngle;
        }
        // Create chart legend
        const item = document.createElement("div");
        item.className = "legend-item";
        const dot = document.createElement("span");
        dot.className = "legend-dot";
        dot.style.backgroundColor = color;
        const label = document.createElement("span");
        label.textContent = status;
        const value = document.createElement("strong");
        value.className = "legend-count";
        value.textContent = count;
        item.appendChild(dot);
        item.appendChild(label);
        item.appendChild(value);
        legend.appendChild(item);
    });
    if (segments.length > 0) {
        donut.style.background = "conic-gradient(" + segments.join(", ") + ")";
    } else {
        donut.style.background = "#e2e8f0";
    }
}

// Add a table cell
function addCell(row, value) {
    const cell = document.createElement("td");
    cell.textContent = value ?? "—";
    row.appendChild(cell);
    return cell;
}

// Render contract alert tables
function renderAlerts(containerId,
    records,
    expired = false) {
    const container = $(containerId);
    container.replaceChildren();
    if (records.length === 0) {
        const message = document.createElement("div");
        message.className = "empty-message";
        message.textContent = expired
            ? "No expired contracts."
            : "No contracts expiring " + expiryWindow + ".";
        container.appendChild(message);
        return;
    }
    const wrapper = document.createElement("div");
    wrapper.className = "table-container";
    const table = document.createElement("table");
    const head = document.createElement("thead");
    const headerRow = document.createElement("tr");
    ["Contract No.",
    "Employee",
    "Contract Type",
    "End Date",
    expired
        ? "Days Overdue"
        : "Days Remaining",
    "Action"].forEach(title => {
        const th = document.createElement("th");
        th.textContent = title;
        headerRow.appendChild(th);
    });
    head.appendChild(headerRow);
    table.appendChild(head);
    const body = document.createElement("tbody");
    records.forEach(record => {
        const row = document.createElement("tr");
        addCell(row, record.contract_number);
        const employeeCell = document.createElement("td");
        const employeeLink = document.createElement("a");
        employeeLink.className = "record-link";
        employeeLink.href = "/employees/" + encodeURIComponent(record.staff_uuid);
        window.IntegrationUI.guardEmployeeLink(employeeLink, record);
        employeeLink.textContent = record.employee_name;
        employeeCell.appendChild(employeeLink);
        row.appendChild(employeeCell);
        addCell(row, record.contract_type);
        addCell(row, record.end_date);
        const daysCell = addCell(row, new ContractView(record).remainingText("—", false));
        daysCell.className = expired
            ? "expired-status"
            : "expiry-status";
        const actionCell = document.createElement("td");
        const link = document.createElement("a");
        link.className = "record-link";
        link.href = "/contracts/" + encodeURIComponent(record.id);
        link.textContent = "View Contract";
        actionCell.appendChild(link);
        row.appendChild(actionCell);
        body.appendChild(row);
    });
    table.appendChild(body);
    wrapper.appendChild(table);
    container.appendChild(wrapper);
}

// Role-based quick actions
function renderQuickActions(permissions) {
    $("quickAddContract").hidden = !permissions.can_manage_records;
    $("quickUploadDocument").hidden = !permissions.can_manage_records;
    $("quickSettings").hidden = !permissions.is_admin;
}

// Load live dashboard data
async function loadDashboard() {
    if (isLoading) {
        return;
    }
    isLoading = true;
    $("refreshButton").disabled = true;
    $("refreshButton").textContent = "Refreshing...";
    $("errorMessage").hidden = true;
    try {
        const response = await fetch("/api/dashboard",
        {
            credentials: "same-origin",
            cache: "no-store"
        });
        if (response.status === 401) {
            window.location.replace("/login");
            return;
        }
        if (!response.ok) {
            throw new Error("Unable to load dashboard data.");
        }
        const data = await response.json();
        renderStatistics(data);
        renderDepartmentChart(data.employees.by_department);
        renderContractChart(data.contracts);
        renderAlerts("expiryAlerts", data.expiry_alerts);
        renderAlerts("expiredAlerts",
        data.expired_contracts, true);
        renderQuickActions(data.permissions);
        $("lastUpdated").textContent = "Last updated: " + new Date().toLocaleString();
    } catch (error) {
        $("errorMessage").textContent = error.message;
        $("errorMessage").hidden = false;
    } finally {
        isLoading = false;
        $("refreshButton").disabled = false;
        $("refreshButton").textContent = "Refresh Dashboard";
    }
}

// Refresh button
$("refreshButton").addEventListener("click", loadDashboard);

// Initialize dashboard
loadDashboard();
