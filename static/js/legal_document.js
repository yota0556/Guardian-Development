document.addEventListener("DOMContentLoaded", () => {

    const printButton = document.getElementById(
        "policy-print-button"
    );

    if (!printButton) {
        return;
    }

    printButton.hidden = false;

    printButton.addEventListener("click", () => {

        window.print();

    });

});