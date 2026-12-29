# RStudio: set the working directory to the extracted folder, then Source.
# Only publication-level evidence is read. No packages, patient records or models.
local({
  read_table <- function(path) {
    # Mark UTF-8 without converting Chinese text through the system code page.
    tab <- read.csv(path, encoding = "UTF-8", colClasses = "character",
                    check.names = FALSE, na.strings = character(), fill = FALSE)
    names(tab)[1] <- sub("^\ufeff", "", names(tab)[1])
    tab
  }
  evidence <- read_table("evidence.csv")
  audit <- read_table("methods-audit.csv")
  dictionary <- read_table("dictionary.csv")
  stopifnot(
    identical(names(evidence), dictionary$field),
    all(c("paper_id", "id", "state", "page", "quote", "revision", "endpoint",
          "methods_page", "methods_quote") %in% names(evidence)),
    all(c("paper_id", "id", "page", "methods_page", "interaction_status",
          "missing_fields", "manual_codes") %in% names(audit)),
    nrow(evidence) > 0L, !anyDuplicated(evidence$id),
    all(grepl("^[1-9][0-9]*$", evidence$id)),
    all(grepl("^[1-9][0-9]*$", evidence$paper_id)),
    all(evidence$state == "confirmed"),
    all(nzchar(evidence$revision)), all(nzchar(evidence$endpoint)),
    all(grepl("^[1-9][0-9]*$", evidence$page)), all(nchar(evidence$quote) >= 8L),
    all((evidence$methods_page == "" & evidence$methods_quote == "") |
        (grepl("^[1-9][0-9]*$", evidence$methods_page) & nchar(evidence$methods_quote) >= 8L)),
    identical(evidence$id, audit$id), identical(evidence$paper_id, audit$paper_id),
    identical(evidence$page, audit$page), identical(evidence$methods_page, audit$methods_page),
    all(audit$interaction_status %in% c("formal", "subgroup", "check", "missing"))
  )
  cat(sprintf("Checked %d result rows from %d papers.\n",
              nrow(evidence), length(unique(evidence$paper_id))))
  print(table(audit$interaction_status, dnn = "Interaction evidence (rows)"))
  review <- audit$interaction_status != "formal" | nzchar(audit$missing_fields) | nzchar(audit$manual_codes)
  cat(sprintf("%d rows with interaction or methods questions.\n", sum(review)))
  if (any(review)) {
    print(audit[review, c("paper_id", "id", "page", "interaction_status", "missing_fields", "manual_codes")],
          row.names = FALSE)
  }
  invisible(NULL)
})
