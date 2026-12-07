#!/usr/bin/env bash
# Shared by the two Compose helpers after they have secured the state directory.
prepare_frontend_key() {
  if [[ -v MARKWEAVE_FRONTEND_KEY ]]; then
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
  [[ "$key_definition" =~ ^MARKWEAVE_FRONTEND_KEY=[A-Za-z0-9+/]{43}=$ ]] ||
    fail "The stored quickstart frontend key file is invalid."
  export MARKWEAVE_FRONTEND_KEY="${key_definition#MARKWEAVE_FRONTEND_KEY=}"
}
