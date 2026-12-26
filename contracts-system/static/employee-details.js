'use strict';

const staffUuid = document.body.dataset.staffUuid;

async function loadEmployeeDetails() {
    try {
        const response = await fetch("/api/employees/" + encodeURIComponent(staffUuid));
        if (!response.ok) {
            throw new Error(response.status === 404
                ? "Employee not found."
                : "Unable to load employee details.");
        }
        const employee = await response.json();
        document.getElementById("profileName").textContent = employee.name;
        document.getElementById("profilePosition").textContent = employee.position;
        const profileStatus = document.getElementById("profileStatus");
        profileStatus.textContent = employee.status;
        profileStatus.classList.toggle("active",
        (employee.status_code === "active" || String(employee.status).toLowerCase() === "active"));
        document.getElementById("avatar").textContent = employee.name.split(" ").filter(Boolean).map(word => word[0]).slice(0, 2).join("").toUpperCase();
        document.getElementById("staffId").textContent = employee.staff_id;
        document.getElementById("fullName").textContent = employee.name;
        document.getElementById("department").textContent = employee.department;
        document.getElementById("position").textContent = employee.position;
        document.getElementById("status").textContent = employee.status;
        document.getElementById("employeeContent").hidden = false;
    } catch (error) {
        document.getElementById("errorMessage").textContent = error.message;
    }
}

// Load employee-related contracts
async function loadEmployeeContracts() {
    const container = document.getElementById("employeeContracts");
    const count = document.getElementById("contractCount");
    try {
        const response = await fetch("/api/contracts?staff_uuid=" + encodeURIComponent(staffUuid));
        if (!response.ok) {
            throw new Error("Unable to load employee contracts.");
        }
        const contracts = await response.json();
        container.replaceChildren();
        count.textContent = contracts.length + " contract(s) found.";
        if (contracts.length === 0) {
            container.textContent = "No employment contracts found.";
            return;
        }
        contracts.forEach(contract => {
            const card = document.createElement("div");
            card.className = "linked-contract";
            const title = document.createElement("strong");
            title.textContent = contract.contract_number;
            const type = document.createElement("p");
            type.textContent = "Type: " + contract.contract_type;
            const endDate = document.createElement("p");
            endDate.textContent = "End Date: " + (contract.end_date || "No fixed end date");
            const status = document.createElement("p");
            status.textContent = "Status: " + contract.status;
            status.style.color = new ContractView(contract).style.color;
            const link = document.createElement("a");
            link.href = "/contracts/" + encodeURIComponent(contract.id);
            link.textContent = "View Contract";
            link.className = "contract-link";
            card.appendChild(title);
            card.appendChild(type);
            card.appendChild(endDate);
            card.appendChild(status);
            card.appendChild(link);
            container.appendChild(card);
        });
    } catch (error) {
        container.textContent = error.message;
        container.style.color = "#dc2626";
        count.textContent = "";
    }
}

// Load employee-related personnel documents
async function loadEmployeeDocuments() {
    const container = document.getElementById("employeeDocuments");
    const count = document.getElementById("documentCount");
    try {
        const response = await fetch("/api/documents?staff_uuid=" + encodeURIComponent(staffUuid));
        if (!response.ok) {
            throw new Error("Unable to load personnel documents.");
        }
        const documents = await response.json();
        container.replaceChildren();
        count.textContent = documents.length + " document(s) found.";

        // Empty document records
        if (documents.length === 0) {
            container.textContent = "No personnel documents found.";
            return;
        }

        // Display employee document records
        documents.forEach(doc => {
            const card = document.createElement("div");
            card.className = "linked-document";
            // File name
            const title = document.createElement("strong");
            title.textContent = doc.filename;
            // Document category
            const category = document.createElement("p");
            category.textContent = "Category: " + doc.document_type;
            // Upload date
            const uploadedAt = document.createElement("p");
            const date = new Date(doc.uploaded_at);
            uploadedAt.textContent = "Uploaded: " + (doc.uploaded_at &&
                !Number.isNaN(date.getTime())
                ? date.toLocaleString()
                : "Not available");
            // Document notes
            const notes = document.createElement("p");
            notes.textContent = "Notes: " + (doc.notes || "No additional notes.");
            // Add document information
            card.appendChild(title);
            card.appendChild(category);
            card.appendChild(uploadedAt);
            card.appendChild(notes);
            // Download document
            if (doc.has_file) {
                const downloadLink = document.createElement("a");
                downloadLink.href = "/api/documents/" + encodeURIComponent(doc.id) + "/download";
                downloadLink.textContent = "Download";
                downloadLink.className = "contract-link";
                card.appendChild(downloadLink);
            } else {
                const unavailable = document.createElement("p");
                unavailable.textContent = "File not available.";
                unavailable.style.color = "#dc2626";
                card.appendChild(unavailable);
            }
            container.appendChild(card);
        });
    } catch (error) {
        container.textContent = error.message;
        container.style.color = "#dc2626";
        count.textContent = "";
    }
}

// Initialize employee details and related records
loadEmployeeDetails();
loadEmployeeContracts();
if (document.body.dataset.userRole !== "Viewer") loadEmployeeDocuments();
