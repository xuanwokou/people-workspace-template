'use strict';

const expiryWindow = document.body.dataset.expiryWindow;
const searchInput = document.getElementById("searchInput");
const statusFilter = document.getElementById("statusFilter");
let latestRequest = 0;

// Load contract statistics
async function loadStatistics() {
    try {
        const response = await fetch("/api/contract-stats");
        if (!response.ok) {
            throw new Error("Unable to load contract statistics.");
        }
        const data = await response.json();
        document.getElementById("totalContracts").textContent = data.total_contracts;
        document.getElementById("activeContracts").textContent = data.active_contracts;
        document.getElementById("expiringContracts").textContent = data.expiring_soon;
        document.getElementById("expiredContracts").textContent = data.expired_contracts;
        document.getElementById("pendingContracts").textContent = data.pending_contracts;
        const warning = document.getElementById("expiryWarning");
        warning.hidden = data.expiring_soon === 0;
        warning.textContent = data.expiring_soon + (data.expiring_soon === 1 ? " contract" : " contracts") + " will expire " + expiryWindow + ".";
        document.getElementById("statisticsError").textContent = "";
    } catch (error) {
        document.getElementById("statisticsError").textContent = error.message;
    }
}

// Use the same headers and values in the wide table and narrow record layout.
const contractRows = document.getElementById("contractTable");
const headings = contractRows.closest("table").tHead.rows[0].cells;
function addCell(row, field, value) {
    const cell = row.insertCell();
    cell.dataset.label = headings[cell.cellIndex].textContent;
    cell.className = "contract-" + field;
    if (value instanceof Node) cell.appendChild(value);
    else cell.textContent = value ?? "—";
    return cell;
}

// Load contract records
async function loadContracts() {
    const requestId = ++latestRequest;
    const params = new URLSearchParams({
        keyword: searchInput.value,
        status: statusFilter.value
    });
    const table = contractRows;
    const errorMessage = document.getElementById("errorMessage");
    const resultCount = document.getElementById("resultCount");
    try {
        const response = await fetch("/api/contracts?" + params.toString());
        if (!response.ok) {
            throw new Error("Unable to load contracts.");
        }
        const contracts = await response.json();
        if (requestId !== latestRequest) {
            return;
        }
        table.replaceChildren();
        errorMessage.textContent = "";
        contracts.forEach(contract => {
            const row = document.createElement("tr");
            row.className = "contract-record";
            addCell(row, "number", contract.contract_number);
            addCell(row, "staff", contract.staff_id);
            const employeeLink = document.createElement("a");
            employeeLink.textContent = contract.employee_name;
            employeeLink.className = "employee-link";
            window.IntegrationUI.guardEmployeeLink(employeeLink, contract);
            addCell(row, "employee", employeeLink);
            addCell(row, "type", contract.contract_type);
            addCell(row, "start", contract.start_date);
            addCell(row, "end", contract.end_date || "Open-ended");
            const view = new ContractView(contract);
            const daysCell = addCell(row, "remaining", view.remainingText());
            if (contract.status === "Expiring Soon") {
                daysCell.classList.add("orange");
            } else if (contract.status === "Expired") {
                daysCell.classList.add("red");
            }
            const badge = document.createElement("span");
            view.renderBadge(badge);
            addCell(row, "status", badge);

            const detailsLink = document.createElement("a");
            detailsLink.href = "/contracts/" + encodeURIComponent(contract.id);
            detailsLink.textContent = "Details";
            detailsLink.setAttribute("aria-label", "View details for " + contract.contract_number);
            detailsLink.className = "details-button";
            addCell(row, "action", detailsLink);
            table.appendChild(row);
        });
        if (contracts.length === 0) {
            const row = document.createElement("tr");
            const cell = document.createElement("td");
            cell.colSpan = headings.length;
            cell.className = "empty-state";
            cell.textContent = "No contracts found.";
            row.appendChild(cell);
            table.appendChild(row);
        }
        resultCount.textContent = "Showing " + contracts.length + (contracts.length === 1 ? " contract" : " contracts");
    } catch (error) {
        if (requestId !== latestRequest) {
            return;
        }
        table.replaceChildren();
        resultCount.textContent = "";
        errorMessage.textContent = error.message;
    }
}

// Search and filter events
searchInput.addEventListener("input", loadContracts);
statusFilter.addEventListener("change", loadContracts);

// Initial page load
loadStatistics();
loadContracts();
