'use strict';

const searchInput = document.getElementById("searchInput");
const categoryFilter = document.getElementById("categoryFilter");
const employeeFilter = document.getElementById("employeeFilter");
let latestRequest = 0;

// Load document statistics
async function loadStatistics() {
    const errorMessage = document.getElementById("statisticsError");
    try {
        const response = await fetch("/api/document-stats");
        if (!response.ok) {
            throw new Error("Unable to load document statistics.");
        }
        const data = await response.json();
        document.getElementById("totalDocuments").textContent = data.total_documents;
        document.getElementById("employeesWithDocuments").textContent = data.employees_with_documents;
        document.getElementById("totalCategories").textContent = data.total_categories;
        errorMessage.textContent = "";
    } catch (error) {
        errorMessage.textContent = error.message;
    }
}

// Load document categories
async function loadCategories() {
    const response = await fetch("/api/document-types");
    if (!response.ok) {
        throw new Error("Unable to load document categories.");
    }
    const categories = await response.json();
    categories.forEach(category => {
        const option = document.createElement("option");
        option.value = category;
        option.textContent = category;
        categoryFilter.appendChild(option);
    });
}

// Load employee filter
async function loadEmployees() {
    const response = await fetch("/api/employees");
    if (!response.ok) {
        throw new Error("Unable to load employees.");
    }
    const employees = await response.json();
    employees.forEach(employee => {
        const option = document.createElement("option");
        option.value = employee.id;
        option.textContent = employee.staff_id + " - " + employee.name;
        employeeFilter.appendChild(option);
    });
    const requestedEmployee = new URLSearchParams(window.location.search).get("staff_uuid");
    if (requestedEmployee) { if (![...employeeFilter.options].some(option => option.value === requestedEmployee)) employeeFilter.add(new Option("Selected employee unavailable", requestedEmployee)); employeeFilter.value = requestedEmployee; }
}

// Create table cell
function addCell(row, value) {
    const cell = document.createElement("td");
    cell.textContent = value ?? "—";
    row.appendChild(cell);
    return cell;
}

// Format uploaded date
function formatDateTime(value) {
    if (!value) {
        return "—";
    }
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) {
        return "—";
    }
    return date.toLocaleString();
}

// Load personnel document records
async function loadDocuments() {
    const requestId = ++latestRequest;
    const table = document.getElementById("documentTable");
    const resultCount = document.getElementById("resultCount");
    const errorMessage = document.getElementById("errorMessage");
    const params = new URLSearchParams({
        keyword: searchInput.value,
        staff_uuid: employeeFilter.value,
        document_type: categoryFilter.value
    });
    try {
        const response = await fetch("/api/documents?" + params.toString());
        if (!response.ok) {
            throw new Error("Unable to load personnel documents.");
        }
        const documents = await response.json();
        if (requestId !== latestRequest) {
            return;
        }
        table.replaceChildren();
        errorMessage.textContent = "";
        documents.forEach(doc => {
            const row = document.createElement("tr");
            // Document filename
            const fileCell = addCell(row, doc.filename);
            fileCell.className = "file-name";
            // Staff ID
            addCell(row, doc.staff_id);
            // Employee link
            const employeeCell = document.createElement("td");
            const employeeLink = document.createElement("a");
            employeeLink.className = "employee-link";
            employeeLink.href = "/employees/" + encodeURIComponent(doc.staff_uuid);
            window.IntegrationUI.guardEmployeeLink(employeeLink, doc);
            employeeLink.textContent = doc.employee_name;
            employeeCell.appendChild(employeeLink);
            row.appendChild(employeeCell);
            // Document category
            const categoryCell = document.createElement("td");
            const categoryLabel = document.createElement("span");
            categoryLabel.className = "category-label";
            categoryLabel.textContent = doc.document_type;
            categoryCell.appendChild(categoryLabel);
            row.appendChild(categoryCell);
            // Uploaded date and notes
            addCell(row,
            formatDateTime(doc.uploaded_at));
            addCell(row,
            doc.notes || "—");
            // Document actions
            const actionCell = document.createElement("td");
            if (doc.has_file) {
                const downloadLink = document.createElement("a");
                downloadLink.className = "action-button";
                downloadLink.href = "/api/documents/" + encodeURIComponent(doc.id) + "/download";
                downloadLink.textContent = "Download";
                actionCell.appendChild(downloadLink);
            }
            // Delete document
            const deleteButton = document.createElement("button");
            deleteButton.className = "action-button delete-button";
            deleteButton.textContent = "Delete";
            deleteButton.type = "button";
            deleteButton.disabled = false;
            deleteButton.addEventListener("click", function() {
                deleteDocument(doc.id,
                doc.filename, deleteButton);
            });
            actionCell.appendChild(deleteButton);
            row.appendChild(actionCell);
            table.appendChild(row);
        });
        // Empty document list
        if (documents.length === 0) {
            const row = document.createElement("tr");
            const cell = document.createElement("td");
            cell.colSpan = 7;
            cell.className = "empty-state";
            cell.textContent = "No personnel documents found.";
            row.appendChild(cell);
            table.appendChild(row);
        }
        resultCount.textContent = "Showing " + documents.length + " document(s)";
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
searchInput.addEventListener("input", loadDocuments);
categoryFilter.addEventListener("change", loadDocuments);
employeeFilter.addEventListener("change", loadDocuments);

// Initialize document management page
async function initializePage() {
    const filterError = document.getElementById("filterError");
    loadStatistics();
    const results = await Promise.allSettled([loadCategories(),
    loadEmployees()]);
    const errors = results.filter(result => result.status === "rejected").map(result => result.reason.message);
    filterError.textContent = errors.join(" ");
    await loadDocuments();
}

// Delete personnel document
async function deleteDocument(documentId,
    filename,
    button) {
    const confirmed = window.confirm("Are you sure you want to delete this document?\n\n" + "File: " + filename + "\n\n" + "This action cannot be undone.");
    if (!confirmed) {
        return;
    }
    button.disabled = true;
    button.textContent = "Deleting...";
    try {
        const response = await fetch("/api/documents/" + encodeURIComponent(documentId),
        {
            method: "DELETE"
        });
        const result = await response.json().catch(() => ({}));
        if (!response.ok) {
            throw new Error(result.error ||
            "Unable to delete document.");
        }
        if (result.warning) {
            alert(result.message + "\n\nWarning: " + result.warning);
        } else {
            alert("Personnel document deleted successfully.");
        }

        // Refresh document statistics and list
        await Promise.all([loadStatistics(),
        loadDocuments()]);
    } catch (error) {
        alert(error.message);
    } finally {
        button.disabled = false;
        button.textContent = "Delete";
    }
}

// Initialize document management page
initializePage();
