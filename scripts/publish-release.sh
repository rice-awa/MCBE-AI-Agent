#!/usr/bin/env bash
# Only called by the publish job, after both test jobs and asset validation pass.
set -euo pipefail

tag="${1:?missing tag}"
commit="${2:?missing commit}"
[[ "$tag" =~ ^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]]
version="${tag#v}"
name="MCBE AI Agent $tag"
addon="dist/release/MCBE-AI-Agent-$tag.mcaddon"
source="dist/release/MCBE-AI-Agent-$version-src.zip"
notes="dist/release/notes.md"
for file in "$addon" "$source" "$notes"; do
  [[ -s "$file" ]] || { echo "Missing release file: $file" >&2; exit 1; }
done

verify_remote_tag() {
  local refs sha ref tagged="" peeled=""
  refs=$(git ls-remote origin "refs/tags/$tag" "refs/tags/$tag^{}")
  while read -r sha ref; do
    case "$ref" in
      "refs/tags/$tag") tagged="$sha" ;;
      "refs/tags/$tag^{}") peeled="$sha" ;;
    esac
  done <<< "$refs"
  [[ -n "$tagged" && "${peeled:-$tagged}" == "$commit" ]] ||
    { echo "Remote tag $tag no longer points to $commit" >&2; exit 1; }
}

lookup_release() {
  gh api --paginate "repos/$GH_REPO/releases?per_page=100" \
    --jq '.[] | select(.tag_name == "'"$tag"'") | [.id, .draft] | @tsv'
}

verify_remote_tag
record=$(lookup_release)
if [[ -z "$record" ]]; then
  gh release create "$tag" --verify-tag --draft --title "$name" --notes-file "$notes"
  record=$(lookup_release)
fi
[[ "$record" != *$'\n'* ]] || { echo "Multiple releases for $tag" >&2; exit 1; }
read -r release_id draft <<< "$record"
[[ "$release_id" =~ ^[0-9]+$ ]] || { echo "Release not found: $tag" >&2; exit 1; }
case "$draft" in
  false) echo "$tag is already public; leaving it unchanged."; exit 0 ;;
  true) ;;
  *) echo "Unexpected release state for $tag" >&2; exit 1 ;;
esac

gh release upload "$tag" "$addon" "$source" --clobber
addon_digest=$(sha256sum "$addon")
source_digest=$(sha256sum "$source")
gh api "repos/$GH_REPO/releases/$release_id" | jq -e \
  --arg tag "$tag" --arg addon "${addon##*/}" --arg src "${source##*/}" \
  --arg ah "sha256:${addon_digest%% *}" --arg sh "sha256:${source_digest%% *}" \
  '.draft and .tag_name == $tag and (.assets | length == 2 and
    any(.[]; .name == $addon and .state == "uploaded" and .digest == $ah) and
    any(.[]; .name == $src and .state == "uploaded" and .digest == $sh))' > /dev/null
verify_remote_tag
gh api --method PATCH "repos/$GH_REPO/releases/$release_id" \
  -F draft=false -f "name=$name" -f "body=$(cat "$notes")" \
  --jq '.html_url'
