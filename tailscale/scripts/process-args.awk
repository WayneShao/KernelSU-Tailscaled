# Read argv as NUL-delimited records, preserving spaces and embedded newlines.
# ENVIRON avoids awk -v escape interpretation of literal arguments.
BEGIN {
    # Use the regex form: BusyBox awk treats a lone NUL separator as empty.
    RS = "[\0]"
    identity = ENVIRON["KST_PROCESS_IDENTITY"]
    required = ENVIRON["KST_PROCESS_ARGUMENT"]
    argument_found = (required == "")
}
$0 == identity { identity_found = 1 }
$0 == required { argument_found = 1 }
END { print identity_found + 0, argument_found + 0 }
