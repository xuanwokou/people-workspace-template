'use strict';

const searchInput = document.getElementById("searchInput");
const departmentFilter = document.getElementById("departmentFilter");
const statusFilter = document.getElementById("statusFilter");
const errorMessage = document.getElementById("errorMessage");
let latestRequest = 0;

// Load employee statistics
async function loadStatistics() {
    try {
        const response = await fetch("/api/employee-stats");
        if (!response.ok) {
            throw new Error("Unable to load statistics.");
        }
        const data = await response.json();
        document.getElementById("totalEmployees").textContent = data.total_employees;
        document.getElementById("activeEmployees").textContent = data.active_employees;
        document.getElementById("inactiveEmployees").textContent = data.total_employees - data.active_employees;
        departmentFilter.replaceChildren(new Option("All Departments", ""));
        data.departments.forEach(department => {
            departmentFilter.add(new Option(department, department));
        });
    } catch (error) {
        errorMessage.textContent = error.message;
    }
}

// Load employee records
async function loadEmployees() {
    const requestId = ++latestRequest;
    const params = new URLSearchParams({
        keyword: searchInput.value,
        department: departmentFilter.value,
        status: statusFilter.value
    });
    const table = document.getElementById("employeeTable");
    const resultCount = document.getElementById("resultCount");
    try {
        const response = await fetch("/api/employees?" + params.toString());
        if (!response.ok) {
            throw new Error("Unable to load employees.");
        }
        const employees = await response.json();
        window.IntegrationUI.populateStatuses(statusFilter, employees);
        if (requestId !== latestRequest) {
            return;
        }
        table.replaceChildren();
        errorMessage.textContent = "";
        employees.forEach(employee => {
            const row = document.createElement("tr");
            const fields = [employee.staff_id,
            employee.name,
            employee.department,
            employee.position];
            fields.forEach(value => {
                const cell = document.createElement("td");
                cell.textContent = value ?? "";
                row.appendChild(cell);
            });
            const statusCell = document.createElement("td");
            const badge = document.createElement("span");
            badge.className = (employee.status_code === "active" || String(employee.status).toLowerCase() === "active")
                ? "badge bg-success"
                : "badge bg-secondary";
            badge.textContent = employee.status;
            statusCell.appendChild(badge);
            row.appendChild(statusCell);

            // Employee details button
            const actionCell = document.createElement("td");
            const detailsLink = document.createElement("a");
            detailsLink.href = "/employees/" + encodeURIComponent(employee.id);
            detailsLink.textContent = "View Details";
            detailsLink.className = "details-button";
            actionCell.appendChild(detailsLink);
            row.appendChild(actionCell);
            table.appendChild(row);
        });
        if (employees.length === 0) {
            const row = document.createElement("tr");
            const cell = document.createElement("td");
            cell.colSpan = 6;
            cell.className = "text-center text-muted py-4";
            cell.textContent = "No employees found.";
            row.appendChild(cell);
            table.appendChild(row);
        }
        resultCount.textContent = "Showing " + employees.length + " employee(s)";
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
searchInput.addEventListener("input", loadEmployees);
departmentFilter.addEventListener("change", loadEmployees);
statusFilter.addEventListener("change", loadEmployees);

// Initial page load
loadStatistics().then(loadEmployees);
