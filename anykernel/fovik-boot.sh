#!/sbin/sh
# Sourced by anykernel.sh. Only operate on the split files and the repacked boot.

fovik_check_boot_header() {
    local file expected bytes
    file=$1
    expected=$2
    bytes=$(wc -c < "$file") || return 1
    [ "$bytes" -ge $((4096 + expected)) ] || return 1
    # Android boot v4 has a 1584-byte header and a 4096-byte first page.
    set -- $(od -An -v -tu4 -N44 "$file")
    [ "$#" = 11 ] && [ "$1" = "$((0x52444e41))" ] && [ "$2" = "$((0x2144494f))" ] &&
        [ "$3" = "$expected" ] && [ "$4" = 0 ] && [ "$6" = 1584 ] && [ "${11}" = 4 ]
}

# The PE headers are in the first page even when magiskboot splits the Image
# at drivers/of/empty_root.dtb. ARM64 image_size includes BSS, unlike raw_end.
fovik_pe_end() {
    od -An -v -tu1 -N4096 "$1" | awk -v total="$2" '
        function le16(p) { return b[p] + 256 * b[p+1] }
        function le32(p) { return le16(p) + 65536 * le16(p+2) }
        { for (i = 1; i <= NF; i++) b[n++] = $i }
        END {
            if (n < 64 || le16(0) != 23117 || le32(56) != 1682788929) exit 1
            pe = le32(60)
            if (pe < 64 || pe + 24 > n || le32(pe) != 17744 || le16(pe+4) != 43620) exit 1
            count = le16(pe+6)
            opt = pe + 24
            size = le16(pe+20)
            table = opt + size
            if (!count || size < 152 || table + 40*count > n || le16(opt) != 523) exit 1
            dirs = le32(opt+108)
            if (dirs < 5 || 112 + 8*dirs > size || le32(opt+144) || le32(opt+148)) exit 1
            raw_end = le32(opt+60)
            if (raw_end < table + 40*count || raw_end > total) exit 1
            for (i = 0; i < count; i++) {
                section = table + 40*i
                raw_size = le32(section+16)
                start = le32(section+20)
                if (!raw_size) continue
                if (start < raw_end || start + raw_size > total) exit 1
                raw_end = start + raw_size
            }
            if (raw_end == le32(opt+60)) exit 1
            print raw_end
        }'
}

# Hash a bounded slice without copying multi-megabyte tails to storage.
fovik_slice_hash() {
    tail -c +$((1 + $2)) "$1" | head -c "$3" | sha256sum | cut -d ' ' -f 1
}

# These exact Image suffixes were carried over by earlier installs. Only
# consume them beyond the current Image, where their PE headers are absent.
fovik_legacy_tail_size() {
    if [ "$3" -ge 20160928 ]; then
        case "$(fovik_slice_hash "$1" "$2" 20160928)" in
            b2549c65da8cd485674e71abd49cbff3bb89e8c9db06885aaaf7c5088888f2d0|\
            ed4d058493d32a4720a04e3d8eb6da0df804958d5210937add5e5d63f69ca40e|\
            08194f626a96ff7f90a6e1a6fe28597f37891d0ec1dcf287f83718a487646474)
                echo 20160928
                return 0 ;;
        esac
    fi
    if [ "$3" -ge 20522112 ] && [ "$(fovik_slice_hash "$1" "$2" 20522112)" = \
        5149d17129b3d1ca20ce88663be773a2662b66d6210f39902aecb61d25db1591 ]; then
        echo 20522112
        return 0
    fi
    return 1
}

# Read a flattened device tree header in big-endian order. Require all blocks
# to fit within this tree, so no unrecognized trailing bytes are discarded.
fovik_fdt_size() {
    od -An -v -tu1 -j "$2" -N40 "$1" | awk -v remaining="$3" '
        function be32(p) { return ((b[p]*256 + b[p+1])*256 + b[p+2])*256 + b[p+3] }
        { for (i = 1; i <= NF; i++) b[n++] = $i }
        END {
            if (n != 40 || be32(0) != 3490578157) exit 1
            size = be32(4)
            tree = be32(8)
            strings = be32(12)
            reserve = be32(16)
            version = be32(20)
            if (size < 72 || size > remaining || version < 16 || be32(24) > 17) exit 1
            if (tree < 40 || tree % 4 || tree + 16 > size) exit 1
            if (reserve < 40 || reserve % 8 || reserve + 16 > size) exit 1
            if (strings < 40 || strings + be32(32) > size) exit 1
            if (be32(24) < 16 || tree + be32(36) > size) exit 1
            print size
        }'
}

fovik_prepare_kernel_dtb() {
    local kernel dtb image prefix length total boundary offset segment start
    kernel="$SPLITIMG/kernel"
    dtb="$SPLITIMG/kernel_dtb"
    image="$AKHOME/Image"
    [ -s "$kernel" ] && [ -s "$image" ] || abort "Missing raw kernel Image."
    prefix=$(wc -c < "$kernel") || abort "Cannot measure split kernel."
    length=0
    if [ -f "$dtb" ]; then
        length=$(wc -c < "$dtb") || abort "Cannot measure kernel_dtb."
    fi
    total=$((prefix + length))
    fovik_check_boot_header "$BOOTIMG" "$total" || abort "Unexpected boot v4 layout or split sizes."
    boundary=$(fovik_pe_end "$kernel" "$total") || abort "Invalid ARM64 PE kernel or security directory."
    [ "$boundary" -ge "$prefix" ] || abort "Split kernel contains unidentified appended data."
    offset=$((boundary - prefix))
    if [ "$offset" -gt 0 ]; then
        [ "$(od -An -v -tx1 -N8 "$dtb" | tr -d ' \n')" = d00dfeed00000048 ] || \
            abort "Unrecognized split inside the raw Image."
    fi
    while [ "$offset" -lt "$length" ]; do
        segment=$(fovik_legacy_tail_size "$dtb" "$offset" "$((length - offset))") || break
        offset=$((offset + segment))
    done
    start=$offset
    while [ "$offset" -lt "$length" ]; do
        segment=$(fovik_fdt_size "$dtb" "$offset" "$((length - offset))") || \
            abort "Unknown or truncated data beyond the kernel."
        offset=$((offset + segment))
    done

    FOVIK_KERNEL_BYTES=$(wc -c < "$image") || abort "Cannot measure Image."
    [ "$(fovik_pe_end "$image" "$FOVIK_KERNEL_BYTES")" = "$FOVIK_KERNEL_BYTES" ] || \
        abort "Package Image must be a complete raw ARM64 PE kernel."
    if [ "$start" -eq "$length" ]; then
        # Keep the split marker file, even when no external DTB remains.  MagiskBoot
        # uses its presence to keep the complete Image instead of splitting it again
        # at the embedded empty_root.dtb marker.
        : > "$dtb" || abort "Cannot clear misidentified kernel tail."
        FOVIK_KERNEL_HASH=$(sha256sum < "$image") || abort "Cannot hash Image."
    else
        if [ "$start" -gt 0 ]; then
            tail -c +$((start + 1)) "$dtb" > "$dtb.new" && \
                [ "$(wc -c < "$dtb.new")" = "$((length - start))" ] && \
                mv -f "$dtb.new" "$dtb" || abort "Cannot retain the appended device trees."
        fi
        FOVIK_KERNEL_BYTES=$((FOVIK_KERNEL_BYTES + length - start))
        FOVIK_KERNEL_HASH=$(cat "$image" "$dtb" | sha256sum) || abort "Cannot hash kernel with device trees."
    fi
    FOVIK_KERNEL_HASH=${FOVIK_KERNEL_HASH%% *}
    [ "${#FOVIK_KERNEL_HASH}" = 64 ] || abort "Invalid expected kernel hash."
    ui_print "Verified kernel layout. Preserving $((length - start)) appended DTB bytes."
}

fovik_validate_boot() {
    local output actual
    output="$AKHOME/boot-new.img"
    [ -n "$FOVIK_KERNEL_BYTES" ] && [ -n "$FOVIK_KERNEL_HASH" ] || abort "Missing kernel validation state."
    fovik_check_boot_header "$output" "$FOVIK_KERNEL_BYTES" || abort "Repacked boot v4 kernel size mismatch."
    actual=$(fovik_slice_hash "$output" 4096 "$FOVIK_KERNEL_BYTES")
    [ "$actual" = "$FOVIK_KERNEL_HASH" ] || abort "Repacked kernel or appended device trees differ."
}
