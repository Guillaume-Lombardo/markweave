#!/usr/bin/env bash
# Shared by the two Compose helpers after they have secured the state directory.
prepare_frontend_key() {
  # List ASCII characters explicitly because ranges depend on locale collation.
  # With 32 bytes, the last Base64 character before "=" has two zero padding bits.
  local key_pattern='^[ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/]{42}[AEIMQUYcgkosw048]=$'
  if [[ -v MARKWEAVE_FRONTEND_KEY ]]; then
    [[ "$MARKWEAVE_FRONTEND_KEY" =~ $key_pattern ]] ||
      fail "MARKWEAVE_FRONTEND_KEY must be 32 bytes encoded as standard Base64 with no trailing newline."
    return 0
  fi

  local key_state_directory="$1"
  local project_name="$2"
  local key_file="$key_state_directory/frontend-$project_name.env"
  local temporary key_definition
  if [[ ! -e "$key_file" && ! -L "$key_file" ]]; then
    temporary="$(mktemp "$key_state_directory/frontend-key.XXXXXX")"
    if ! openssl rand -base64 32 | sed 's/^/MARKWEAVE_FRONTEND_KEY=/' >"$temporary"; then
      rm -f -- "$temporary"
      fail "Could not generate the quickstart frontend key."
    fi
    # Install only if another invocation has not already created the key.
    if ! ln -T -- "$temporary" "$key_file" 2>/dev/null && [[ ! -e "$key_file" ]]; then
      rm -f -- "$temporary"
      fail "Could not save the quickstart frontend key."
    fi
    rm -f -- "$temporary"
  fi

  validate_private_file "$key_file"
  chmod 0600 -- "$key_file"
  key_definition="$(<"$key_file")"
  local stored_key="${key_definition#MARKWEAVE_FRONTEND_KEY=}"
  [[ "$key_definition" == MARKWEAVE_FRONTEND_KEY=* && "$stored_key" =~ $key_pattern ]] ||
    fail "The stored frontend key is invalid. Run down, remove frontend-$project_name.env from the quickstart state directory, then run up again."
  export MARKWEAVE_FRONTEND_KEY="$stored_key"
}
