'use strict';

const contractId = document.body.dataset.contractId;

function setText(id, value) {
    document.getElementById(id).textContent = value ?? "—";
}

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

async function loadContractDetails() {
    try {
        const response = await fetch("/api/contracts/" + encodeURIComponent(contractId));
        if (!response.ok) {
            throw new Error(response.status === 404
                ? "Contract not found."
                : "Unable to load contract details.");
        }
        const contract = await response.json();
        setText("contractTitle", contract.contract_number);
        setText("contractSubtitle",
        contract.contract_type + " Employment Contract");
        // Contract status
        const view = new ContractView(contract);
        view.renderBadge(document.getElementById("contractBadge"));
        // Employee information
        const employeeLink = document.getElementById("employeeLink");
        employeeLink.textContent = contract.employee_name;
        employeeLink.href = "/employees/" + encodeURIComponent(contract.staff_uuid);
        window.IntegrationUI.guardEmployeeLink(employeeLink, contract);
        // Contract information
        setText("contractNumber", contract.contract_number);
        setText("staffId", contract.staff_id);
        setText("contractType", contract.contract_type);
        setText("startDate", contract.start_date);
        setText("endDate",
        contract.end_date ||
        "No fixed end date");
        setText("contractStatus", contract.status);
        // Remaining days
        setText("daysRemaining", view.remainingText("No fixed expiry date"));
        // Notes
        setText("contractNotes",
        contract.notes || "No notes available.");
        // Contract attachment
        if (contract.file_name) {
            setText("attachmentTitle", contract.file_name);
            setText("attachmentInfo",
            "Contract document attached.");
        }
        // Record timestamps
        setText("createdAt",
        formatDateTime(contract.created_at));
        setText("updatedAt",
        formatDateTime(contract.updated_at));
        document.getElementById("contractContent").hidden = false;
    } catch (error) {
        setText("errorMessage", error.message);
    }
}

// Delete contract
const deleteButton = document.getElementById("deleteButton");
deleteButton.addEventListener("click", async function() {
    const contractNumber = document.getElementById("contractNumber").textContent;
    const confirmed = window.confirm("Are you sure you want to delete contract " + contractNumber + "?\n\nThis action cannot be undone.");
    if (!confirmed) {
        return;
    }
    deleteButton.disabled = true;
    deleteButton.textContent = "Deleting...";
    try {
        const response = await fetch("/api/contracts/" + encodeURIComponent(contractId),
        {
            method: "DELETE"
        });
        const result = await response.json();
        if (!response.ok) {
            throw new Error(result.error || "Unable to delete contract.");
        }
        alert("Contract deleted successfully.");
        window.location.href = "/contracts";
    } catch (error) {
        alert(error.message);
        deleteButton.disabled = false;
        deleteButton.textContent = "Delete Contract";
    }
});

// Contract file management
const uploadButton = document.getElementById("uploadButton");
const downloadButton = document.getElementById("downloadButton");
const contractFile = document.getElementById("contractFile");
const uploadMessage = document.getElementById("uploadMessage");

// Update attachment buttons
async function updateAttachmentButtons() {
    uploadButton.disabled = true;
    downloadButton.hidden = true;
    downloadButton.style.display = "none";
    try {
        const response = await fetch("/api/contracts/" + encodeURIComponent(contractId));
        if (!response.ok) {
            throw new Error("Unable to load attachment information.");
        }
        const contract = await response.json();
        if (contract.file_name) {
            uploadButton.style.display = "none";
            downloadButton.hidden = false;
            downloadButton.style.display = "inline-block";
            downloadButton.href = "/api/contracts/" + encodeURIComponent(contractId) + "/download";
        } else {
            uploadButton.style.display = "inline-block";
            uploadButton.disabled = false;
        }
    } catch (error) {
        uploadMessage.textContent = error.message;
        uploadMessage.style.color = "#dc2626";
    }
}

// Open file selection window
uploadButton.addEventListener("click", function() {
    contractFile.click();
});

// Upload selected PDF file
contractFile.addEventListener("change", async function() {
    const file = contractFile.files[0];
    if (!file) {
        return;
    }
    uploadMessage.textContent = "";
    if (!file.name.toLowerCase().endsWith(".pdf")) {
        uploadMessage.textContent = "Only PDF files are allowed.";
        uploadMessage.style.color = "#dc2626";
        contractFile.value = "";
        return;
    }
    if (file.size > 10 * 1024 * 1024) {
        uploadMessage.textContent = "File size cannot exceed 10 MiB.";
        uploadMessage.style.color = "#dc2626";
        contractFile.value = "";
        return;
    }
    const formData = new FormData();
    formData.append("file", file);
    uploadButton.disabled = true;
    uploadButton.textContent = "Uploading...";
    try {
        const response = await fetch("/api/contracts/" + encodeURIComponent(contractId) + "/upload",
        {
            method: "POST",
            body: formData
        });
        const result = await response.json();
        if (!response.ok) {
            throw new Error(result.error || "Upload failed.");
        }
        uploadMessage.textContent = "Contract file uploaded successfully.";
        uploadMessage.style.color = "#16a34a";
        await loadContractDetails();
        await updateAttachmentButtons();
    } catch (error) {
        uploadMessage.textContent = error.message;
        uploadMessage.style.color = "#dc2626";
        await updateAttachmentButtons();
    } finally {
        uploadButton.textContent = "Upload Contract";
        contractFile.value = "";
    }
});

// Initialize contract details and attachments
uploadButton.disabled = true;

// Remove contract attachment
const removeFileButton = document.getElementById("removeFileButton");

// Synchronize attachment removal button
const attachmentObserver = new MutationObserver(function() {
    const hasFile = !downloadButton.hidden;
    removeFileButton.hidden = !hasFile;
    removeFileButton.style.display = hasFile ? "inline-block" : "none";
});
attachmentObserver.observe(downloadButton, {
    attributes: true,
    attributeFilter: ["hidden"]
});

// Remove selected attachment
removeFileButton.addEventListener("click", async function() {
    const confirmed = window.confirm("Are you sure you want to remove this contract file?\n\n" + "The contract record will not be deleted.");
    if (!confirmed) {
        return;
    }
    removeFileButton.disabled = true;
    removeFileButton.textContent = "Removing...";
    try {
        const response = await fetch("/api/contracts/" + encodeURIComponent(contractId) + "/file",
        {
            method: "DELETE"
        });
        const result = await response.json();
        if (!response.ok) {
            throw new Error(result.error || "Unable to remove file.");
        }
        document.getElementById("attachmentTitle").textContent = "No contract file uploaded";
        document.getElementById("attachmentInfo").textContent = "Upload an employment contract document.";
        uploadMessage.textContent = result.warning || "Contract file removed successfully.";
        uploadMessage.style.color = result.warning ? "#d97706" : "#16a34a";
        await loadContractDetails();
        await updateAttachmentButtons();
    } catch (error) {
        uploadMessage.textContent = error.message;
        uploadMessage.style.color = "#dc2626";
    } finally {
        removeFileButton.disabled = false;
        removeFileButton.textContent = "Remove File";
    }
});

// Initialize contract details and attachments
loadContractDetails().then(updateAttachmentButtons);
