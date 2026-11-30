/* IP control talks to saved devices by IPv4 literal; public hosts and DNS are refused. */
#define MAX_IP_DEVICES 16
#define MAX_IP_COMMANDS 64
#define MAX_IP_PAYLOAD 512
#define MAX_IP_KEY 128
#define IP_CONNECT_SECONDS 2.0
#define IP_COMMAND_SECONDS 3.0

static int ip_protocol_known(const char *protocol) {
    static const char *names[] = {"denon", "onkyo", "roku", "bravia", "wol", "http", "tcp", "udp"};
    size_t i;
    for (i = 0; i < sizeof(names) / sizeof(names[0]); i++) if (!strcmp(names[i], protocol)) return 1;
    return 0;
}

static int ip_default_port(const char *protocol) {
    if (!strcmp(protocol, "denon")) return 23;
    if (!strcmp(protocol, "onkyo")) return 60128;
    if (!strcmp(protocol, "roku")) return 8060;
    if (!strcmp(protocol, "bravia")) return 80;
    if (!strcmp(protocol, "wol")) return 9;
    if (!strcmp(protocol, "http")) return 80;
    return 0;
}

static int ip_mac(const char *text, unsigned char *mac) {
    size_t i;
    if (strlen(text) != 17) return 0;
    for (i = 0; i < 6; i++) {
        int a = hexval(text[i * 3]), b = hexval(text[i * 3 + 1]);
        if (a < 0 || b < 0) return 0;
        if (i < 5 && text[i * 3 + 2] != ':' && text[i * 3 + 2] != '-') return 0;
        mac[i] = (unsigned char)((a << 4) | b);
    }
    return 1;
}

/* Loopback stays closed so a saved device can never reach the hub's own API. */
static int ip_host_allowed(const char *host, int broadcast) {
    struct in_addr address;
    unsigned long bits;
    if (inet_pton(AF_INET, host, &address) != 1) return 0;
    bits = (unsigned long)ntohl(address.s_addr);
#ifdef IP_CONTROL_ALLOW_LOOPBACK
    if ((bits >> 24) == 127) return 1;
#endif
    if ((bits >> 24) == 10) return 1;
    if ((bits >> 20) == 0xac1) return 1;
    if ((bits >> 16) == 0xc0a8) return 1;
    if ((bits >> 16) == 0xa9fe) return 1;
    return broadcast && bits == 0xffffffffUL;
}

static int ip_payload_allowed(const char *payload, const char *protocol) {
    const unsigned char *p = (const unsigned char *)payload;
    int frames = !strcmp(protocol, "tcp") || !strcmp(protocol, "udp") || !strcmp(protocol, "http");
    size_t n = 0;
    while (p[n]) {
        if (p[n] == 127) return 0;
        if (p[n] < 32 && (!frames || (p[n] != '\r' && p[n] != '\n' && p[n] != '\t'))) return 0;
        n++;
    }
    if (!strcmp(protocol, "roku") && strchr(payload, ' ')) return 0;
    if (n > MAX_IP_PAYLOAD) return 0;
    return n > 0 || !strcmp(protocol, "wol");
}

static int ip_key_allowed(const char *key) {
    const unsigned char *p = (const unsigned char *)key;
    size_t n = 0;
    while (p[n]) {
        if (p[n] < 32 || p[n] == 127) return 0;
        n++;
    }
    return n <= MAX_IP_KEY;
}

static double ip_now(void) {
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (double)t.tv_sec + (double)t.tv_nsec / 1000000000.0;
}

static void ip_remaining(int fd, double deadline) {
    struct timeval timeout;
    double left = deadline - ip_now();
    if (left < 0.05) left = 0.05;
    timeout.tv_sec = (time_t)left;
    timeout.tv_usec = (long)((left - (double)timeout.tv_sec) * 1000000.0);
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout));
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof(timeout));
}

static int ip_connect(const char *host, int port, double deadline, char *err, size_t errlen) {
    struct sockaddr_in address;
    struct timeval timeout;
    fd_set ready;
    socklen_t size = sizeof(int);
    double left;
    int fd, flags, code = 0;

    memset(&address, 0, sizeof(address));
    address.sin_family = AF_INET;
    address.sin_port = htons((unsigned short)port);
    if (inet_pton(AF_INET, host, &address.sin_addr) != 1) {
        snprintf(err, errlen, "%s is not an IPv4 address.", host);
        return -1;
    }
    fd = socket(AF_INET, SOCK_STREAM, 0);
    if (fd < 0) {
        snprintf(err, errlen, "Socket failed: %s", strerror(errno));
        return -1;
    }
    flags = fcntl(fd, F_GETFL, 0);
    if (flags >= 0) fcntl(fd, F_SETFL, flags | O_NONBLOCK);
    if (connect(fd, (struct sockaddr *)&address, sizeof(address)) != 0) {
        if (errno != EINPROGRESS) {
            snprintf(err, errlen, "Connect to %s:%d failed: %s", host, port, strerror(errno));
            close(fd);
            return -1;
        }
        left = deadline - ip_now();
        if (left > IP_CONNECT_SECONDS) left = IP_CONNECT_SECONDS;
        if (left <= 0) {
            snprintf(err, errlen, "Connect to %s:%d timed out.", host, port);
            close(fd);
            return -1;
        }
        timeout.tv_sec = (time_t)left;
        timeout.tv_usec = (long)((left - (double)timeout.tv_sec) * 1000000.0);
        FD_ZERO(&ready);
        FD_SET(fd, &ready);
        if (select(fd + 1, NULL, &ready, NULL, &timeout) <= 0) {
            snprintf(err, errlen, "Connect to %s:%d timed out.", host, port);
            close(fd);
            return -1;
        }
        if (getsockopt(fd, SOL_SOCKET, SO_ERROR, &code, &size) != 0 || code != 0) {
            snprintf(err, errlen, "Connect to %s:%d failed: %s", host, port, strerror(code ? code : ECONNREFUSED));
            close(fd);
            return -1;
        }
    }
    if (flags >= 0) fcntl(fd, F_SETFL, flags);
    ip_remaining(fd, deadline);
    return fd;
}

static int ip_send_all(int fd, const char *bytes, size_t len) {
    size_t sent = 0;
    while (sent < len) {
        ssize_t n = send(fd, bytes + sent, len - sent, 0);
        if (n <= 0) return -1;
        sent += (size_t)n;
    }
    return 0;
}

static int ip_http_status(const char *line) {
    if (strlen(line) < 12 || strncmp(line, "HTTP/", 5) != 0) return 0;
    return atoi(line + 9);
}

static int ip_reply_status(int fd, double deadline, char *err, size_t errlen) {
    char line[128];
    size_t n = 0;
    int code;
    while (n + 1 < sizeof(line) && ip_now() < deadline) {
        char c;
        ssize_t got;
        ip_remaining(fd, deadline);
        got = recv(fd, &c, 1, 0);
        if (got != 1) break;
        line[n++] = c;
        if (c == '\n') break;
    }
    line[n] = 0;
    code = ip_http_status(line);
    if (code >= 200 && code < 300) return 0;
    snprintf(err, errlen, "HTTP status %d", code);
    return -1;
}

static int ip_send_request(const char *host, int port, const char *request, size_t len, double deadline, char *err, size_t errlen) {
    int fd = ip_connect(host, port, deadline, err, errlen), rc = -1;
    if (fd < 0) return -1;
    if (ip_send_all(fd, request, len) != 0) snprintf(err, errlen, "Send to %s:%d failed: %s", host, port, strerror(errno));
    else rc = ip_reply_status(fd, deadline, err, errlen);
    close(fd);
    return rc;
}

static int ip_send_bytes(const char *host, int port, const char *bytes, size_t len, double deadline, char *err, size_t errlen) {
    int fd = ip_connect(host, port, deadline, err, errlen), rc = -1;
    if (fd < 0) return -1;
    if (ip_send_all(fd, bytes, len) != 0) snprintf(err, errlen, "Send to %s:%d failed: %s", host, port, strerror(errno));
    else rc = 0;
    close(fd);
    return rc;
}

static int ip_send_datagram(const char *host, int port, const char *bytes, size_t len, int broadcast, char *err, size_t errlen) {
    struct sockaddr_in address;
    ssize_t sent;
    int fd, on = broadcast;
    memset(&address, 0, sizeof(address));
    address.sin_family = AF_INET;
    address.sin_port = htons((unsigned short)port);
    if (inet_pton(AF_INET, host, &address.sin_addr) != 1) {
        snprintf(err, errlen, "%s is not an IPv4 address.", host);
        return -1;
    }
    fd = socket(AF_INET, SOCK_DGRAM, 0);
    if (fd < 0) {
        snprintf(err, errlen, "Socket failed: %s", strerror(errno));
        return -1;
    }
    if (broadcast) setsockopt(fd, SOL_SOCKET, SO_BROADCAST, &on, sizeof(on));
    sent = sendto(fd, bytes, len, 0, (struct sockaddr *)&address, sizeof(address));
    if (sent != (ssize_t)len) snprintf(err, errlen, "Send to %s:%d failed: %s", host, port, strerror(errno));
    close(fd);
    return sent == (ssize_t)len ? 0 : -1;
}

static int ip_unescape(const char *in, char *out, size_t outlen) {
    size_t n = 0;
    while (*in) {
        char c = *in++;
        if (c == '\\') {
            int a, b;
            switch (*in) {
                case 'r': c = '\r'; break;
                case 'n': c = '\n'; break;
                case 't': c = '\t'; break;
                case '\\': c = '\\'; break;
                case 'x':
                    if (!in[1] || !in[2]) return -1;
                    a = hexval(in[1]);
                    b = hexval(in[2]);
                    if (a < 0 || b < 0) return -1;
                    c = (char)((a << 4) | b);
                    in += 2;
                    break;
                default: return -1;
            }
            in++;
        }
        if (n + 1 >= outlen) return -1;
        out[n++] = c;
    }
    out[n] = 0;
    return (int)n;
}

static int ip_url_spaces(const char *in, char *out, size_t outlen) {
    size_t n = 0;
    while (*in) {
        if (*in == ' ') {
            if (n + 3 >= outlen) return -1;
            memcpy(out + n, "%20", 3);
            n += 3;
        } else {
            if (n + 1 >= outlen) return -1;
            out[n] = *in;
            n++;
        }
        in++;
    }
    out[n] = 0;
    return (int)n;
}

static int ip_xml_text(const char *in, char *out, size_t outlen) {
    size_t n = 0;
    while (*in) {
        const char *text = *in == '&' ? "&amp;" : *in == '<' ? "&lt;" : *in == '>' ? "&gt;" : NULL;
        size_t add = text ? strlen(text) : 1;
        if (n + add >= outlen) return -1;
        if (text) memcpy(out + n, text, add);
        else out[n] = *in;
        n += add;
        in++;
    }
    out[n] = 0;
    return (int)n;
}

static void ip_be32(char *out, unsigned long value) {
    out[0] = (char)((value >> 24) & 0xff);
    out[1] = (char)((value >> 16) & 0xff);
    out[2] = (char)((value >> 8) & 0xff);
    out[3] = (char)(value & 0xff);
}

static int ip_send_line(const char *host, int port, const char *payload, double deadline, char *err, size_t errlen) {
    char data[MAX_IP_PAYLOAD + 4];
    int n = snprintf(data, sizeof(data), "%s\r", payload);
    if (n < 0 || (size_t)n >= sizeof(data)) {
        snprintf(err, errlen, "Payload is too long.");
        return -1;
    }
    return ip_send_bytes(host, port, data, (size_t)n, deadline, err, errlen);
}

static int ip_send_escaped(const char *host, int port, const char *payload, int datagram, double deadline, char *err, size_t errlen) {
    char raw[MAX_IP_PAYLOAD * 2];
    int n = ip_unescape(payload, raw, sizeof(raw));
    if (n < 0) {
        snprintf(err, errlen, "Payload has an invalid escape.");
        return -1;
    }
    if (datagram) return ip_send_datagram(host, port, raw, (size_t)n, 0, err, errlen);
    return ip_send_bytes(host, port, raw, (size_t)n, deadline, err, errlen);
}

static int ip_send_onkyo(const char *host, int port, const char *payload, double deadline, char *err, size_t errlen) {
    char packet[MAX_IP_PAYLOAD + 32], data[MAX_IP_PAYLOAD + 8];
    int n = snprintf(data, sizeof(data), "!1%s\r", payload);
    if (n < 0 || (size_t)n >= sizeof(data)) {
        snprintf(err, errlen, "Payload is too long.");
        return -1;
    }
    memcpy(packet, "ISCP", 4);
    ip_be32(packet + 4, 16);
    ip_be32(packet + 8, (unsigned long)n);
    memcpy(packet + 12, "\x01\x00\x00\x00", 4);
    memcpy(packet + 16, data, (size_t)n);
    return ip_send_bytes(host, port, packet, 16 + (size_t)n, deadline, err, errlen);
}

static int ip_send_denon_http(const char *host, int port, const char *payload, double deadline, char *err, size_t errlen) {
    char request[MAX_IP_PAYLOAD * 3 + 1024], query[MAX_IP_PAYLOAD * 3 + 1];
    int n;
    if (ip_url_spaces(payload, query, sizeof(query)) < 0) {
        snprintf(err, errlen, "Payload is too long.");
        return -1;
    }
    n = snprintf(request, sizeof(request),
        "GET /goform/formiPhoneAppDirect.xml?%s HTTP/1.1\r\nHost: %s:%d\r\n"
        "Content-Length: 0\r\nConnection: close\r\n\r\n", query, host, port);
    if (n < 0 || (size_t)n >= sizeof(request)) {
        snprintf(err, errlen, "Payload is too long.");
        return -1;
    }
    return ip_send_request(host, port, request, (size_t)n, deadline, err, errlen);
}

static int ip_send_roku(const char *host, int port, const char *payload, double deadline, char *err, size_t errlen) {
    char request[MAX_IP_PAYLOAD + 1024];
    int n = snprintf(request, sizeof(request),
        "POST /%s HTTP/1.1\r\nHost: %s:%d\r\nContent-Length: 0\r\nConnection: close\r\n\r\n", payload, host, port);
    if (n < 0 || (size_t)n >= sizeof(request)) {
        snprintf(err, errlen, "Payload is too long.");
        return -1;
    }
    return ip_send_request(host, port, request, (size_t)n, deadline, err, errlen);
}

static int ip_send_bravia(const cJSON *device, const char *host, int port, const char *payload, double deadline, char *err, size_t errlen) {
    char body[MAX_IP_PAYLOAD * 5 + 384], request[MAX_IP_PAYLOAD * 5 + 1024], code[MAX_IP_PAYLOAD * 5 + 1];
    int n;
    if (ip_xml_text(payload, code, sizeof(code)) < 0) {
        snprintf(err, errlen, "Payload is too long.");
        return -1;
    }
    n = snprintf(body, sizeof(body),
        "<?xml version=\"1.0\"?><s:Envelope xmlns:s=\"http://schemas.xmlsoap.org/soap/envelope/\" "
        "s:encodingStyle=\"http://schemas.xmlsoap.org/soap/encoding/\"><s:Body>"
        "<u:X_SendIRCC xmlns:u=\"urn:schemas-sony-com:service:IRCC:1\"><IRCCCode>%s</IRCCCode>"
        "</u:X_SendIRCC></s:Body></s:Envelope>", code);
    if (n < 0 || (size_t)n >= sizeof(body)) {
        snprintf(err, errlen, "Payload is too long.");
        return -1;
    }
    n = snprintf(request, sizeof(request),
        "POST /sony/IRCC HTTP/1.1\r\nHost: %s:%d\r\nContent-Type: text/xml; charset=UTF-8\r\n"
        "SOAPACTION: \"urn:schemas-sony-com:service:IRCC:1#X_SendIRCC\"\r\nX-Auth-PSK: %s\r\n"
        "Content-Length: %d\r\nConnection: close\r\n\r\n%s",
        host, port, lj_str(device, "key"), n, body);
    if (n < 0 || (size_t)n >= sizeof(request)) {
        snprintf(err, errlen, "Payload is too long.");
        return -1;
    }
    return ip_send_request(host, port, request, (size_t)n, deadline, err, errlen);
}

static int ip_send_wol(const cJSON *device, const char *host, int port, char *err, size_t errlen) {
    unsigned char mac[6], packet[6 + 16 * 6];
    size_t len = 6;
    int i;
    if (!ip_mac(lj_str(device, "mac"), mac)) {
        snprintf(err, errlen, "The saved device has no MAC address.");
        return -1;
    }
    memset(packet, 0xff, 6);
    for (i = 0; i < 16; i++) {
        memcpy(packet + len, mac, 6);
        len += 6;
    }
    for (i = 0; i < 3; i++) {
        if (i) usleep(100000);
        if (ip_send_datagram(host, port, (const char *)packet, len, 1, err, errlen) != 0) return -1;
    }
    return 0;
}

static int ip_split_line(const char *line, char *first, size_t first_len, char *second, size_t second_len) {
    size_t n;
    while (*line == ' ' || *line == '\t') line++;
    n = strcspn(line, " \t\r\n");
    if (!n || n >= first_len) return -1;
    memcpy(first, line, n);
    first[n] = 0;
    line += n;
    while (*line == ' ' || *line == '\t') line++;
    n = strcspn(line, " \t\r\n");
    if (!n || n >= second_len) return -1;
    memcpy(second, line, n);
    second[n] = 0;
    return 0;
}

static int ip_send_generic_http(const char *host, int port, const char *payload, double deadline, char *err, size_t errlen) {
    char request[MAX_IP_PAYLOAD * 3 + 1024], method[8], path[MAX_IP_PAYLOAD + 1];
    const char *newline = strchr(payload, '\n'), *body = "";
    int n;
    if (ip_split_line(payload, method, sizeof(method), path, sizeof(path)) != 0) {
        snprintf(err, errlen, "Payload needs a method and a path on the first line.");
        return -1;
    }
    if (strcmp(method, "GET") && strcmp(method, "POST") && strcmp(method, "PUT")) {
        snprintf(err, errlen, "Only GET, POST and PUT are supported.");
        return -1;
    }
    if (newline) body = newline + 1;
    if (!body[0]) {
        n = snprintf(request, sizeof(request),
            "%s %s HTTP/1.1\r\nHost: %s:%d\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
            method, path, host, port);
    } else {
        n = snprintf(request, sizeof(request),
            "%s %s HTTP/1.1\r\nHost: %s:%d\r\nContent-Type: %s\r\nContent-Length: %d\r\n"
            "Connection: close\r\n\r\n%s",
            method, path, host, port,
            body[0] == '{' || body[0] == '[' ? "application/json" : "text/plain",
            (int)strlen(body), body);
    }
    if (n < 0 || (size_t)n >= sizeof(request)) {
        snprintf(err, errlen, "Payload is too long.");
        return -1;
    }
    return ip_send_request(host, port, request, (size_t)n, deadline, err, errlen);
}

static int ip_send_payload(const cJSON *device, const char *protocol, const char *host, int port,
                           const char *payload, double deadline, char *err, size_t errlen) {
    if (!strcmp(protocol, "denon"))
        return port == 23 ? ip_send_line(host, port, payload, deadline, err, errlen)
                          : ip_send_denon_http(host, port, payload, deadline, err, errlen);
    if (!strcmp(protocol, "onkyo")) return ip_send_onkyo(host, port, payload, deadline, err, errlen);
    if (!strcmp(protocol, "roku")) return ip_send_roku(host, port, payload, deadline, err, errlen);
    if (!strcmp(protocol, "bravia")) return ip_send_bravia(device, host, port, payload, deadline, err, errlen);
    if (!strcmp(protocol, "wol")) return ip_send_wol(device, host, port, err, errlen);
    if (!strcmp(protocol, "http")) return ip_send_generic_http(host, port, payload, deadline, err, errlen);
    if (!strcmp(protocol, "tcp")) return ip_send_escaped(host, port, payload, 0, deadline, err, errlen);
    return ip_send_escaped(host, port, payload, 1, deadline, err, errlen);
}

static cJSON *ip_load(void) {
    cJSON *root = resource_read(IP_DEVICE_STORE, "devices");
    if (root) return root;
    root = cJSON_CreateObject();
    if (!root) return NULL;
    if (!cJSON_AddNumberToObject(root, "version", 1) || !cJSON_AddArrayToObject(root, "devices")) {
        cJSON_Delete(root);
        return NULL;
    }
    return root;
}

static int ip_write_empty(const char *path) {
    cJSON *root = cJSON_CreateObject();
    int rc = -1;
    if (root && cJSON_AddNumberToObject(root, "version", 1) && cJSON_AddArrayToObject(root, "devices"))
        rc = lj_write(path, root);
    cJSON_Delete(root);
    return rc;
}

static int ip_save(cJSON *root) {
    int rc = resource_write(IP_DEVICE_STORE, root);
    if (!rc) { chmod(IP_DEVICE_STORE, 0600); sync(); }
    return rc;
}

static cJSON *ip_find_device(const cJSON *root, const char *id) {
    cJSON *item;
    if (!id || !id[0]) return NULL;
    cJSON_ArrayForEach(item, lj_get(root, "devices")) if (!strcmp(lj_str(item, "id"), id)) return item;
    return NULL;
}

static cJSON *ip_find_command(const cJSON *device, const char *name) {
    cJSON *item;
    if (!name || !name[0]) return NULL;
    cJSON_ArrayForEach(item, lj_get(device, "commands")) if (!strcmp(lj_str(item, "name"), name)) return item;
    return NULL;
}

static cJSON *ip_commands_of(cJSON *device) {
    cJSON *commands = lj_get(device, "commands");
    if (cJSON_IsArray(commands)) return commands;
    if (commands) cJSON_DeleteItemFromObjectCaseSensitive(device, "commands");
    return cJSON_AddArrayToObject(device, "commands");
}

static int ip_put(cJSON *object, const char *key, cJSON *item) {
    int ok;
    if (!item) return -1;
    ok = lj_get(object, key) ? cJSON_ReplaceItemInObjectCaseSensitive(object, key, item)
                             : cJSON_AddItemToObject(object, key, item);
    if (!ok) cJSON_Delete(item);
    return ok ? 0 : -1;
}

static int ip_put_string(cJSON *object, const char *key, const char *value) {
    return ip_put(object, key, cJSON_CreateString(value));
}

static int make_ip_device_id(const cJSON *root, char *out, size_t outlen) {
    char stem[32];
    int pick = 1;
    snprintf(stem, sizeof(stem), "ip_%ld_%d", (long)time(NULL), (int)(getpid() % 10000));
    snprintf(out, outlen, "%s", stem);
    while (ip_find_device(root, out) != NULL) {
        if (++pick > MAX_IP_DEVICES) return 0;
        snprintf(out, outlen, "%s_%d", stem, pick);
    }
    return 1;
}

static int ip_port(const cJSON *device) {
    int port = lj_int(device, "port", 0);
    return port > 0 ? port : ip_default_port(lj_str(device, "protocol"));
}

static const char *ip_host_of(const cJSON *device) {
    const char *host = lj_str(device, "host");
    if (!host[0] && !strcmp(lj_str(device, "protocol"), "wol")) return "255.255.255.255";
    return host;
}

static int upsert_ip_device(const char *device_id, const char *name, const char *protocol, const char *host, int port,
                            const char *mac, const char *key, char *msg, size_t msglen, char *created, size_t createdlen) {
    unsigned char mac_bytes[6];
    char id[48];
    const char *target = host;
    cJSON *root, *device = NULL;
    int wol, adding = !(device_id && device_id[0]), rc = -1;

    if (!ip_protocol_known(protocol)) {
        snprintf(msg, msglen, "Choose a supported IP protocol.");
        return -1;
    }
    if (!safe_label(name) || strlen(name) > 128) {
        snprintf(msg, msglen, "IP device needs a name.");
        return -1;
    }
    wol = !strcmp(protocol, "wol");
    if (!target[0] && wol) target = "255.255.255.255";
    if (!ip_host_allowed(target, wol)) {
        snprintf(msg, msglen, "Enter a private IPv4 address for the device.");
        return -1;
    }
    if (port <= 0) port = ip_default_port(protocol);
    if (port < 1 || port > 65535) {
        snprintf(msg, msglen, "Enter an IP port between 1 and 65535.");
        return -1;
    }
    if (mac[0] && !ip_mac(mac, mac_bytes)) {
        snprintf(msg, msglen, "Enter the MAC address as AA:BB:CC:DD:EE:FF.");
        return -1;
    }
    if (wol && !mac[0]) {
        snprintf(msg, msglen, "Wake-on-LAN needs the device MAC address.");
        return -1;
    }
    if (!ip_key_allowed(key)) {
        snprintf(msg, msglen, "IP device key is too long.");
        return -1;
    }
    root = ip_load();
    if (!root) {
        snprintf(msg, msglen, "The IP device list needs SSH repair.");
        return -1;
    }
    if (!adding) {
        if (!safe_bt_store_id(device_id)) {
            snprintf(msg, msglen, "Invalid IP device id.");
            goto done;
        }
        device = ip_find_device(root, device_id);
        if (!device) {
            snprintf(msg, msglen, "IP device %s was not found.", device_id);
            goto done;
        }
    } else {
        if (cJSON_GetArraySize(lj_get(root, "devices")) >= MAX_IP_DEVICES) {
            snprintf(msg, msglen, "IP device limit reached.");
            goto done;
        }
        device = cJSON_CreateObject();
        if (!device || !make_ip_device_id(root, id, sizeof(id)) || ip_put_string(device, "id", id) ||
            !cJSON_AddItemToArray(lj_get(root, "devices"), device)) {
            cJSON_Delete(device);
            snprintf(msg, msglen, "IP device could not be created.");
            goto done;
        }
    }
    if (ip_put_string(device, "name", name) || ip_put_string(device, "protocol", protocol) ||
        ip_put_string(device, "host", target) || ip_put(device, "port", cJSON_CreateNumber(port)) ||
        ip_put_string(device, "mac", mac) || (key[0] && ip_put_string(device, "key", key)) ||
        (!lj_get(device, "key") && ip_put_string(device, "key", "")) || !ip_commands_of(device)) {
        snprintf(msg, msglen, "Failed to save IP device.");
        goto done;
    }
    backup_settings();
    if (ip_save(root) != 0) {
        snprintf(msg, msglen, "Failed to save IP devices.");
        goto done;
    }
    if (created && createdlen && adding) snprintf(created, createdlen, "%s", id);
    snprintf(msg, msglen, "Saved IP device %s.", name);
    rc = 0;
done:
    cJSON_Delete(root);
    return rc;
}

static int delete_ip_device(const char *device_id, char *msg, size_t msglen) {
    cJSON *root, *device;
    int rc = -1;
    if (!safe_bt_store_id(device_id)) {
        snprintf(msg, msglen, "Invalid IP device id.");
        return -1;
    }
    root = ip_load();
    if (!root) {
        snprintf(msg, msglen, "The IP device list needs SSH repair.");
        return -1;
    }
    device = ip_find_device(root, device_id);
    if (!device) {
        snprintf(msg, msglen, "IP device %s was not found.", device_id);
        cJSON_Delete(root);
        return -1;
    }
    cJSON_Delete(cJSON_DetachItemViaPointer(lj_get(root, "devices"), device));
    backup_settings();
    if (ip_save(root) != 0) snprintf(msg, msglen, "Failed to delete IP device.");
    else {
        snprintf(msg, msglen, "Deleted IP device %s.", device_id);
        rc = 0;
    }
    cJSON_Delete(root);
    return rc;
}

static int ip_command_name_ok(const char *name) {
    return safe_label(name) && strlen(name) <= 127;
}

static int upsert_ip_command(const char *device_id, const char *old_name, const char *name, const char *payload,
                             char *msg, size_t msglen) {
    cJSON *root, *device, *commands, *command = NULL;
    const char *protocol;
    int rc = -1;
    if (!safe_bt_store_id(device_id) || !ip_command_name_ok(name)) {
        snprintf(msg, msglen, "IP command needs a saved device and command name.");
        return -1;
    }
    root = ip_load();
    if (!root) {
        snprintf(msg, msglen, "The IP device list needs SSH repair.");
        return -1;
    }
    device = ip_find_device(root, device_id);
    if (!device) {
        snprintf(msg, msglen, "IP device %s was not found.", device_id);
        cJSON_Delete(root);
        return -1;
    }
    protocol = lj_str(device, "protocol");
    if (!ip_payload_allowed(payload, protocol)) {
        snprintf(msg, msglen, "IP command payload is missing or too long.");
        goto done;
    }
    commands = ip_commands_of(device);
    if (old_name && old_name[0]) {
        if (!safe_label(old_name)) {
            snprintf(msg, msglen, "Invalid old IP command name.");
            goto done;
        }
        command = ip_find_command(device, old_name);
        if (!command) {
            snprintf(msg, msglen, "IP command %s was not found.", old_name);
            goto done;
        }
        if (strcmp(old_name, name) && ip_find_command(device, name)) {
            snprintf(msg, msglen, "IP command %s already exists.", name);
            goto done;
        }
    } else {
        if (ip_find_command(device, name)) {
            snprintf(msg, msglen, "IP command %s already exists.", name);
            goto done;
        }
        if (cJSON_GetArraySize(commands) >= MAX_IP_COMMANDS) {
            snprintf(msg, msglen, "IP command limit reached for this device.");
            goto done;
        }
        command = cJSON_CreateObject();
        if (!command || !cJSON_AddItemToArray(commands, command)) {
            cJSON_Delete(command);
            snprintf(msg, msglen, "IP command could not be created.");
            goto done;
        }
    }
    if (ip_put_string(command, "name", name) || ip_put_string(command, "payload", payload)) {
        snprintf(msg, msglen, "Failed to save IP command.");
        goto done;
    }
    backup_settings();
    if (ip_save(root) != 0) {
        snprintf(msg, msglen, "Failed to save IP commands.");
        goto done;
    }
    snprintf(msg, msglen, "Saved IP command %s.", name);
    rc = 0;
done:
    cJSON_Delete(root);
    return rc;
}

static int delete_ip_command(const char *device_id, const char *name, char *msg, size_t msglen) {
    cJSON *root, *device, *command;
    int rc = -1;
    if (!safe_bt_store_id(device_id) || !safe_label(name)) {
        snprintf(msg, msglen, "IP command needs a saved device and command name.");
        return -1;
    }
    root = ip_load();
    if (!root) {
        snprintf(msg, msglen, "The IP device list needs SSH repair.");
        return -1;
    }
    device = ip_find_device(root, device_id);
    if (!device) {
        snprintf(msg, msglen, "IP device %s was not found.", device_id);
        cJSON_Delete(root);
        return -1;
    }
    command = ip_find_command(device, name);
    if (!command) {
        snprintf(msg, msglen, "IP command %s was not found.", name);
        cJSON_Delete(root);
        return -1;
    }
    cJSON_Delete(cJSON_DetachItemViaPointer(lj_get(device, "commands"), command));
    backup_settings();
    if (ip_save(root) != 0) snprintf(msg, msglen, "Failed to delete IP command.");
    else {
        snprintf(msg, msglen, "Deleted IP command %s.", name);
        rc = 0;
    }
    cJSON_Delete(root);
    return rc;
}

static int import_ip_commands(const char *device_id, const cJSON *incoming, char *msg, size_t msglen) {
    cJSON *root, *device, *commands, *item;
    const char *protocol;
    int count = 0, rc = -1;
    if (!safe_bt_store_id(device_id) || !cJSON_IsArray(incoming) || !cJSON_GetArraySize(incoming)) {
        snprintf(msg, msglen, "IP import needs a saved device and a list of commands.");
        return -1;
    }
    root = ip_load();
    if (!root) {
        snprintf(msg, msglen, "The IP device list needs SSH repair.");
        return -1;
    }
    device = ip_find_device(root, device_id);
    if (!device) {
        snprintf(msg, msglen, "IP device %s was not found.", device_id);
        cJSON_Delete(root);
        return -1;
    }
    protocol = lj_str(device, "protocol");
    commands = ip_commands_of(device);
    cJSON_ArrayForEach(item, incoming) {
        const char *name = lj_str(item, "name"), *payload = lj_str(item, "payload");
        cJSON *added;
        if (!ip_command_name_ok(name) || !ip_payload_allowed(payload, protocol)) {
            snprintf(msg, msglen, "IP import needs command names and payloads.");
            goto done;
        }
        if (ip_find_command(device, name)) continue;
        if (cJSON_GetArraySize(commands) >= MAX_IP_COMMANDS) {
            snprintf(msg, msglen, "IP command limit reached for this device.");
            goto done;
        }
        added = cJSON_CreateObject();
        if (!added || ip_put_string(added, "name", name) || ip_put_string(added, "payload", payload) ||
            !cJSON_AddItemToArray(commands, added)) {
            cJSON_Delete(added);
            snprintf(msg, msglen, "IP commands could not be imported.");
            goto done;
        }
        count++;
    }
    backup_settings();
    if (ip_save(root) != 0) {
        snprintf(msg, msglen, "Failed to save IP commands.");
        goto done;
    }
    snprintf(msg, msglen, "Imported %d IP commands.", count);
    rc = 0;
done:
    cJSON_Delete(root);
    return rc;
}

static int send_ip_command(const char *device_id, const char *name, char *msg, size_t msglen) {
    cJSON *root = ip_load(), *device = ip_find_device(root, device_id), *command;
    const char *protocol, *host, *payload;
    char err[256] = "";
    int port, rc = -1;

    if (!device) {
        snprintf(msg, msglen, "IP device %s was not found.", device_id);
        cJSON_Delete(root);
        return -1;
    }
    command = ip_find_command(device, name);
    if (!command) {
        snprintf(msg, msglen, "IP command %s was not found.", name);
        cJSON_Delete(root);
        return -1;
    }
    protocol = lj_str(device, "protocol");
    host = ip_host_of(device);
    port = ip_port(device);
    payload = lj_str(command, "payload");
    if (!ip_protocol_known(protocol)) snprintf(err, sizeof(err), "The saved device has an unknown protocol.");
    else if (!ip_host_allowed(host, !strcmp(protocol, "wol")) || port < 1 || port > 65535)
        snprintf(err, sizeof(err), "%s:%d is outside the allowed private networks.", host, port);
    else if (!ip_payload_allowed(payload, protocol)) snprintf(err, sizeof(err), "The saved payload is not valid.");
    else rc = ip_send_payload(device, protocol, host, port, payload, ip_now() + IP_COMMAND_SECONDS, err, sizeof(err));
    snprintf(msg, msglen, "%s IP command %s on %s. %s", rc == 0 ? "Sent" : "Failed to send", name, lj_str(device, "name"), err);
    cJSON_Delete(root);
    return rc;
}

static void send_ip_devices(int fd, int owner) {
    cJSON *root = ip_load(), *out = cJSON_CreateObject();
    cJSON *devices = out ? cJSON_AddArrayToObject(out, "devices") : NULL, *device, *command;
    cJSON_AddBoolToObject(out, "ok", 1);
    cJSON_ArrayForEach(device, lj_get(root, "devices")) {
        cJSON *item, *commands;
        if (!lj_str(device, "id")[0] || !lj_str(device, "name")[0]) continue;
        item = cJSON_CreateObject();
        commands = item ? cJSON_AddArrayToObject(item, "commands") : NULL;
        if (!item || !commands) { cJSON_Delete(item); continue; }
        cJSON_AddStringToObject(item, "id", lj_str(device, "id"));
        cJSON_AddStringToObject(item, "name", lj_str(device, "name"));
        cJSON_AddStringToObject(item, "protocol", lj_str(device, "protocol"));
        cJSON_AddStringToObject(item, "host", ip_host_of(device));
        cJSON_AddNumberToObject(item, "port", ip_port(device));
        cJSON_AddStringToObject(item, "mac", lj_str(device, "mac"));
        cJSON_AddBoolToObject(item, "hasKey", lj_str(device, "key")[0] != 0);
        cJSON_ArrayForEach(command, lj_get(device, "commands")) {
            cJSON *saved = cJSON_CreateObject();
            if (!saved) continue;
            cJSON_AddStringToObject(saved, "name", lj_str(command, "name"));
            if (owner) cJSON_AddStringToObject(saved, "payload", lj_str(command, "payload"));
            if (!cJSON_AddItemToArray(commands, saved)) cJSON_Delete(saved);
        }
        if (!cJSON_AddItemToArray(devices, item)) cJSON_Delete(item);
    }
    lj_reply(fd, "200 OK", out);
    cJSON_Delete(out);
    cJSON_Delete(root);
}
