/* Evaluation plugin. Mosquitto 2.0.22, stock broker, no patch.
 * Identity is the username. The evaluation broker sets
 * use_username_as_clientid, and this file checks the password at
 * MOSQ_EVT_BASIC_AUTH before it records the context.
 *
 * Pieces, each measured on 127.0.0.1:19783 before this file existed:
 *   stamp on arrival; pointer plus SHA-256 record; command read denied
 *   when that source is suspect; retained floor relabel and command
 *   clear; retained presence notice; will write refused when the
 *   identity is disconnected or the write comes from an older context.
 * The capture broker is not this file and is not this configuration.
 *
 * C1' runs on the floor publish path and never denies it. A cycle miss,
 * a gap miss, a bad order, a wrong QoS and an alarm past two episodes
 * are logged and delivered. Silence logs "telemetry missing" and does
 * not mark the identity suspect, restrict it, or refuse the next publish.
 *
 * Three evidence events inside 600 s mark the identity suspect and take
 * the same restrict path as admin/restrict. Evidence is a cycle miss, a
 * gap outside catch-up, a bad order, a wrong QoS, an unknown topic, or a
 * denied publish, subscribe or will. One publish is one event. An alarm
 * and a silence notice are not evidence. admin/clear removes the mark
 * and the evidence times. A clear is not evidence.
 * On restriction (escalation or admin/restrict) a live session is kicked
 * without the will so the reconnect runs the read check on any queue.
 * plugin_opt no_kick=1 disables that kick for the comparison run.
 *
 * Catch-up after a reconnect exempts the gap rule and the cycle
 * accountant, but only for ceil(outage / T) + 1 cycles. Outage is the
 * plugin's disconnect-to-reconnect time. A second reconnect of the same
 * identity inside 600 s is one evidence event, and each further one is
 * another. One publish is still one event.
 */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#if defined(__APPLE__)
#include <CommonCrypto/CommonDigest.h>
#include <CommonCrypto/CommonKeyDerivation.h>
#else
#include <openssl/evp.h>
#include <openssl/sha.h>
#define CC_SHA256_DIGEST_LENGTH SHA256_DIGEST_LENGTH
static void CC_SHA256(const void *data, uint32_t len, unsigned char *md)
{
	SHA256(data, (size_t)len, md);
}
#endif
#include "mosquitto.h"
#include "mosquitto_broker.h"
#include "mosquitto_plugin.h"
#include "mqtt_protocol.h"

#define EVICT_AFTER 3660
#define BUCKETS 65536
#define MAX_CREDS 128
#define MAX_SESSIONS 128
#define MAX_SHADOWS 512

static mosquitto_plugin_id_t *pid;
static FILE *logf;
static const char *admin_prefix = "clinical-";
static int kick_on_restrict = 1;

static void note(const char *line);

#define LAT_CAP 262144

static uint64_t lat_total[LAT_CAP];
static uint64_t lat_rules[LAT_CAP];
static unsigned lat_n;
static uint64_t lat_acl_ns;
static uint64_t lat_rules_ns;
static int lat_pending;

static uint64_t nowns(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

static int lat_cmp(const void *a, const void *b)
{
	uint64_t x = *(const uint64_t *)a;
	uint64_t y = *(const uint64_t *)b;
	return (x > y) - (x < y);
}

static uint64_t lat_at(uint64_t *sorted, unsigned n, double p)
{
	double rank = p * (double)n;
	unsigned index = (unsigned)rank;
	if((double)index != rank){
		index++;
	}
	if(index == 0){
		return sorted[0];
	}
	index--;
	if(index >= n){
		index = n - 1;
	}
	return sorted[index];
}

static void lat_dump(void)
{
	FILE *out;
	unsigned i;
	uint64_t total_med;
	uint64_t total_p99;
	uint64_t rules_med;
	char line[240];
	if(!lat_n){
		return;
	}
	out = fopen("/tmp/labeltest/h7-latency-ns.txt", "w");
	if(out){
		for(i = 0; i < lat_n; i++){
			fprintf(out, "%llu %llu\n",
					(unsigned long long)lat_total[i],
					(unsigned long long)lat_rules[i]);
		}
		fclose(out);
	}
	qsort(lat_total, lat_n, sizeof lat_total[0], lat_cmp);
	qsort(lat_rules, lat_n, sizeof lat_rules[0], lat_cmp);
	total_med = lat_n % 2 ? lat_total[lat_n / 2]
			: (lat_total[lat_n / 2 - 1] + lat_total[lat_n / 2]) / 2;
	total_p99 = lat_at(lat_total, lat_n, 0.99);
	rules_med = lat_n % 2 ? lat_rules[lat_n / 2]
			: (lat_rules[lat_n / 2 - 1] + lat_rules[lat_n / 2]) / 2;
	snprintf(line, sizeof line,
			"H7 samples=%u added_median_ns=%llu added_p99_ns=%llu rules_median_ns=%llu",
			lat_n,
			(unsigned long long)total_med,
			(unsigned long long)total_p99,
			(unsigned long long)rules_med);
	note(line);
}

static void note(const char *line)
{
	struct timespec ts;
	if(!logf){
		logf = fopen("/tmp/labeltest/eval-events.log", "a");
	}
	if(!logf){
		return;
	}
	clock_gettime(CLOCK_REALTIME, &ts);
	fprintf(logf, "%ld.%03ld %s\n", (long)ts.tv_sec, ts.tv_nsec / 1000000L, line);
	fflush(logf);
}

static int b64_digit(char c)
{
	if(c >= 'A' && c <= 'Z') return c - 'A';
	if(c >= 'a' && c <= 'z') return c - 'a' + 26;
	if(c >= '0' && c <= '9') return c - '0' + 52;
	if(c == '+') return 62;
	if(c == '/') return 63;
	return -1;
}

static int b64_decode(const char *in, const char *end, unsigned char *out, int out_max)
{
	int val = 0;
	int bits = -8;
	int len = 0;
	for(; in < end; in++){
		int digit;
		if(*in == '=' || *in == '\0'){
			break;
		}
		digit = b64_digit(*in);
		if(digit < 0){
			return -1;
		}
		val = (val << 6) + digit;
		bits += 6;
		if(bits >= 0){
			if(len >= out_max){
				return -1;
			}
			out[len++] = (unsigned char)((val >> bits) & 0xff);
			bits -= 8;
		}
	}
	return len;
}

struct cred {
	int used;
	char user[64];
	int iterations;
	unsigned char salt[12];
	unsigned char hash[64];
};

static struct cred creds[MAX_CREDS];
static int cred_count;

static int same64(const unsigned char *a, const unsigned char *b)
{
	unsigned char diff = 0;
	int i;
	for(i = 0; i < 64; i++){
		diff |= (unsigned char)(a[i] ^ b[i]);
	}
	return diff == 0;
}

static int password_ok(const char *user, const char *password)
{
	int i;
	unsigned char derived[64];
	if(!user || !password){
		return 0;
	}
	for(i = 0; i < cred_count; i++){
		if(!creds[i].used || strcmp(creds[i].user, user) != 0){
			continue;
		}
#if defined(__APPLE__)
		if(CCKeyDerivationPBKDF(kCCPBKDF2, password, strlen(password),
					creds[i].salt, 12, kCCPRFHmacAlgSHA512,
					(uint)creds[i].iterations, derived, 64) != 0){
			return 0;
		}
#else
		if(PKCS5_PBKDF2_HMAC(password, (int)strlen(password),
					creds[i].salt, 12, creds[i].iterations,
					EVP_sha512(), 64, derived) != 1){
			return 0;
		}
#endif
		return same64(derived, creds[i].hash);
	}
	return 0;
}

static void load_passwords(const char *path)
{
	FILE *handle;
	char line[512];
	cred_count = 0;
	handle = fopen(path, "r");
	if(!handle){
		note("PASSWORD file missing");
		return;
	}
	while(fgets(line, sizeof line, handle)){
		char *hash;
		char *iter;
		char *salt_s;
		char *hash_s;
		struct cred *slot;
		int salt_len;
		int hash_len;
		if(cred_count >= MAX_CREDS){
			note("PASSWORD overflow");
			break;
		}
		if(line[0] == '\0' || line[0] == '#'){
			continue;
		}
		hash = strchr(line, ':');
		if(!hash || strncmp(hash + 1, "$7$", 3) != 0){
			continue;
		}
		*hash = '\0';
		if(strlen(line) == 0 || strlen(line) >= 64){
			continue;
		}
		iter = hash + 4;
		salt_s = strchr(iter, '$');
		if(!salt_s){
			continue;
		}
		*salt_s = '\0';
		salt_s++;
		hash_s = strchr(salt_s, '$');
		if(!hash_s){
			continue;
		}
		*hash_s = '\0';
		hash_s++;
		hash_s[strcspn(hash_s, "\r\n")] = '\0';
		slot = &creds[cred_count];
		memset(slot, 0, sizeof *slot);
		snprintf(slot->user, sizeof slot->user, "%s", line);
		slot->iterations = atoi(iter);
		salt_len = b64_decode(salt_s, salt_s + strlen(salt_s), slot->salt, 12);
		hash_len = b64_decode(hash_s, hash_s + strlen(hash_s), slot->hash, 64);
		if(slot->iterations < 1 || salt_len != 12 || hash_len != 64){
			continue;
		}
		slot->used = 1;
		cred_count++;
	}
	fclose(handle);
	{
		char msg[80];
		snprintf(msg, sizeof msg, "PASSWORD users=%d", cred_count);
		note(msg);
	}
}

struct session {
	int used;
	char id[64];
	const struct mosquitto *current;
	int disconnected;
	int announced;
	int env_init;
	int env_catchup;
	int env_span;
	int env_expect;
	int env_have_first;
	double env_last_first;
	int env_have_floor;
	double env_last_floor;
	int env_silence;
	int env_have_alarm;
	double env_alarm_tokens;
	double env_last_alarm;
	int env_anchor_set[3];
	double env_anchor_t[3];
	int env_anchor_n[3];
	int env_ev_n;
	double env_ev_t[8];
	double env_disc_mono;
	int env_catchup_budget;
	int env_catchup_used;
	int env_re_n;
	double env_re_t[8];
};

static struct session sessions[MAX_SESSIONS];

static struct session *find_session(const char *id)
{
	int i;
	if(!id || !id[0]){
		return NULL;
	}
	for(i = 0; i < MAX_SESSIONS; i++){
		if(sessions[i].used && strcmp(sessions[i].id, id) == 0){
			return &sessions[i];
		}
	}
	return NULL;
}

static struct session *upsert_session(const char *id)
{
	struct session *slot = find_session(id);
	int i;
	if(slot){
		return slot;
	}
	for(i = 0; i < MAX_SESSIONS; i++){
		if(!sessions[i].used){
			slot = &sessions[i];
			memset(slot, 0, sizeof *slot);
			slot->used = 1;
			snprintf(slot->id, sizeof slot->id, "%s", id);
			return slot;
		}
	}
	note("SESSION overflow");
	return NULL;
}

static int is_device(const char *id)
{
	if(!id){
		return 0;
	}
	return strncmp(id, "cardiac-", 8) == 0
		|| strncmp(id, "dispenser-", 10) == 0
		|| strncmp(id, "air-", 4) == 0;
}

static int is_admin(const char *id)
{
	size_t n;
	if(!id || !admin_prefix){
		return 0;
	}
	n = strlen(admin_prefix);
	return strncmp(id, admin_prefix, n) == 0;
}

static int is_floor(const char *topic)
{
	if(!topic){
		return 0;
	}
	return strncmp(topic, "patient-vitals/", 15) == 0
		|| strncmp(topic, "patient-alerts/", 15) == 0
		|| strncmp(topic, "patient-medication/", 19) == 0
		|| strncmp(topic, "patient-environment/", 20) == 0
		|| strncmp(topic, "device-status/", 14) == 0;
}

static int is_command(const char *topic)
{
	return topic && strncmp(topic, "device-commands/", 16) == 0;
}

static int floor_or_command(const char *topic)
{
	return is_floor(topic) || is_command(topic);
}

struct rec {
	struct rec *next;
	const void *ptr;
	unsigned char hash[CC_SHA256_DIGEST_LENGTH];
	char source[64];
	time_t arrival;
};

static struct rec *buckets[BUCKETS];

static uint32_t mix_ptr(const void *ptr)
{
	uintptr_t x = (uintptr_t)ptr;
	x ^= x >> 16;
	x *= 0x9e3779b97f4a7c15ULL;
	return (uint32_t)x;
}

static void remember(const char *source, const void *ptr, const void *payload, uint32_t len)
{
	uint32_t bucket;
	struct rec *rec;
	if(!ptr || !source){
		return;
	}
	bucket = mix_ptr(ptr) & (BUCKETS - 1);
	for(rec = buckets[bucket]; rec; rec = rec->next){
		if(rec->ptr == ptr){
			break;
		}
	}
	if(!rec){
		rec = calloc(1, sizeof *rec);
		if(!rec){
			note("RECORD overflow");
			return;
		}
		rec->next = buckets[bucket];
		buckets[bucket] = rec;
	}
	rec->ptr = ptr;
	CC_SHA256(payload ? payload : "", len, rec->hash);
	snprintf(rec->source, sizeof rec->source, "%s", source);
	rec->arrival = time(NULL);
}

static struct rec *find_rec(const void *ptr)
{
	struct rec *rec;
	time_t now;
	if(!ptr){
		return NULL;
	}
	now = time(NULL);
	for(rec = buckets[mix_ptr(ptr) & (BUCKETS - 1)]; rec; rec = rec->next){
		if(rec->ptr == ptr && now - rec->arrival <= EVICT_AFTER){
			return rec;
		}
	}
	return NULL;
}

static void evict_records(void)
{
	time_t now = time(NULL);
	int i;
	for(i = 0; i < BUCKETS; i++){
		struct rec **link = &buckets[i];
		while(*link){
			if(now - (*link)->arrival > EVICT_AFTER){
				struct rec *dead = *link;
				*link = dead->next;
				free(dead);
			}else{
				link = &(*link)->next;
			}
		}
	}
}

static char suspect[MAX_SESSIONS][64];
static int suspect_n;

static int is_suspect(const char *id)
{
	int i;
	if(!id){
		return 0;
	}
	for(i = 0; i < suspect_n; i++){
		if(strcmp(suspect[i], id) == 0){
			return 1;
		}
	}
	return 0;
}

static void mark_suspect(const char *id)
{
	if(!id || !id[0] || is_suspect(id) || suspect_n >= MAX_SESSIONS){
		return;
	}
	snprintf(suspect[suspect_n], 64, "%s", id);
	suspect_n++;
}

static void clear_suspect(const char *id)
{
	int i;
	struct session *slot;
	if(!id || !id[0]){
		return;
	}
	for(i = 0; i < suspect_n; i++){
		if(strcmp(suspect[i], id) == 0){
			if(i + 1 < suspect_n){
				memmove(suspect[i], suspect[i + 1], (size_t)(suspect_n - i - 1) * 64);
			}
			suspect_n--;
			break;
		}
	}
	slot = find_session(id);
	if(slot){
		slot->env_ev_n = 0;
	}
}

struct shadow {
	int used;
	char id[64];
	char topic[192];
	char *payload;
	uint32_t len;
	int qos;
	int command;
};

static struct shadow shadows[MAX_SHADOWS];

static void remember_retained(const char *id, const char *topic, const void *payload, uint32_t len, int qos)
{
	int i;
	struct shadow *slot = NULL;
	for(i = 0; i < MAX_SHADOWS; i++){
		if(shadows[i].used && strcmp(shadows[i].id, id) == 0 && strcmp(shadows[i].topic, topic) == 0){
			slot = &shadows[i];
			break;
		}
	}
	if(!slot){
		for(i = 0; i < MAX_SHADOWS; i++){
			if(!shadows[i].used){
				slot = &shadows[i];
				memset(slot, 0, sizeof *slot);
				slot->used = 1;
				snprintf(slot->id, sizeof slot->id, "%s", id);
				snprintf(slot->topic, sizeof slot->topic, "%s", topic);
				break;
			}
		}
	}
	if(!slot){
		note("SHADOW overflow");
		return;
	}
	free(slot->payload);
	slot->payload = NULL;
	slot->len = len;
	slot->qos = qos;
	slot->command = is_command(topic);
	if(len > 0 && payload){
		slot->payload = malloc(len);
		if(slot->payload){
			memcpy(slot->payload, payload, len);
		}
	}
}

static void kick_live(const char *id)
{
	struct session *slot;
	int rc;
	char line[160];
	if(!kick_on_restrict || !id || !id[0]){
		return;
	}
	slot = find_session(id);
	if(!slot || !slot->current || slot->disconnected){
		return;
	}
	rc = mosquitto_kick_client_by_clientid(id, false);
	snprintf(line, sizeof line, "KICK id=%s rc=%d why=restrict", id, rc);
	note(line);
}

static void restrict_one(const char *id)
{
	int i;
	char line[256];
	for(i = 0; i < MAX_SHADOWS; i++){
		mosquitto_property *props = NULL;
		int rc;
		if(!shadows[i].used || strcmp(shadows[i].id, id) != 0){
			continue;
		}
		if(shadows[i].command){
			rc = mosquitto_broker_publish_copy(NULL, shadows[i].topic, 0, NULL, shadows[i].qos, true, NULL);
			snprintf(line, sizeof line, "CLEAR topic=%s rc=%d", shadows[i].topic, rc);
		}else{
			mosquitto_property_add_string_pair(&props, MQTT_PROP_USER_PROPERTY, "trust", "suspect");
			mosquitto_property_add_string_pair(&props, MQTT_PROP_USER_PROPERTY, "source", id);
			rc = mosquitto_broker_publish_copy(NULL, shadows[i].topic, (int)shadows[i].len, shadows[i].payload, shadows[i].qos, true, props);
			snprintf(line, sizeof line, "RELABEL topic=%s rc=%d", shadows[i].topic, rc);
		}
		note(line);
	}
}

static void presence(const char *id)
{
	char topic[160];
	char line[320];
	const char *dash;
	const char *trust;
	mosquitto_property *props = NULL;
	int rc;
	if(!id){
		return;
	}
	dash = strrchr(id, '-');
	if(!is_device(id) || !dash || dash == id || dash[1] == '\0'){
		return;
	}
	snprintf(topic, sizeof topic, "%.*s/%s/will", (int)(dash - id), id, dash + 1);
	trust = is_suspect(id) ? "suspect" : "broker";
	mosquitto_property_add_string_pair(&props, MQTT_PROP_USER_PROPERTY, "trust", trust);
	mosquitto_property_add_string_pair(&props, MQTT_PROP_USER_PROPERTY, "source", "broker");
	rc = mosquitto_broker_publish_copy(NULL, topic, (int)strlen("disconnected"), "disconnected", 1, true, props);
	snprintf(line, sizeof line, "PRESENCE id=%s topic=%s trust=%s rc=%d", id, topic, trust, rc);
	note(line);
	if(rc == MOSQ_ERR_SUCCESS){
		struct session *slot = find_session(id);
		if(slot){
			slot->announced = 1;
		}
	}
}

#define CYCLE_SLACK 2

struct envelope_profile {
	const char *prefix;
	double interval;
	double gap_lo;
	double gap_hi;
	int qos;
	int episode_n;
	double isolated_mean;
};

/* Gap bounds are the seven-day fit at margin 0.10. Silence uses the
 * upper bound: the largest training first-topic gap plus 0.10 times
 * the declared interval. */
static const struct envelope_profile envelope_profiles[] = {
	{"cardiac-", 2.0, 1.651, 2.359, 2, 8, 6.0 * 3600.0},
	{"dispenser-", 31.8, 28.539, 35.061, 1, 4, 12.0 * 3600.0},
	{"air-", 33.6, 30.170, 37.021, 0, 4, 12.0 * 3600.0},
};

static double mono_now(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

static const struct envelope_profile *envelope_profile_for(const char *id)
{
	size_t i;
	if(!id){
		return NULL;
	}
	for(i = 0; i < sizeof envelope_profiles / sizeof envelope_profiles[0]; i++){
		if(strncmp(id, envelope_profiles[i].prefix, strlen(envelope_profiles[i].prefix)) == 0){
			return &envelope_profiles[i];
		}
	}
	return NULL;
}

static int envelope_index(const char *id, const char *prefix, int *index)
{
	const char *tail;
	char *end;
	long value;
	tail = id + strlen(prefix);
	value = strtol(tail, &end, 10);
	if(end == tail || *end != '\0' || value < 0 || value > 100000){
		return 0;
	}
	*index = (int)value;
	return 1;
}

static int envelope_topic(const struct envelope_profile *profile, int index, const char *topic, int *pos, int *alarm)
{
	char expected[192];
	int i;
	const char *vital[3];
	const char *alarm_fmt;
	*pos = -1;
	*alarm = 0;
	if(strcmp(profile->prefix, "cardiac-") == 0){
		vital[0] = "patient-vitals/cardiac/%d/ecg";
		vital[1] = "patient-vitals/cardiac/%d/heart-rate";
		vital[2] = "device-status/monitor/%d/health";
		alarm_fmt = "patient-alerts/cardiac/%d/arrhythmia";
	}else if(strcmp(profile->prefix, "dispenser-") == 0){
		vital[0] = "patient-medication/%d/dispensed";
		vital[1] = "patient-medication/%d/adherence";
		vital[2] = "device-status/dispenser/%d/health";
		alarm_fmt = "patient-alerts/dispenser/%d/event";
	}else if(strcmp(profile->prefix, "air-") == 0){
		vital[0] = "patient-environment/air-quality/%d/pm25";
		vital[1] = "patient-environment/air-quality/%d/humidity";
		vital[2] = "device-status/air-quality/%d/health";
		alarm_fmt = "patient-alerts/air-quality/%d/event";
	}else{
		return 0;
	}
	for(i = 0; i < 3; i++){
		snprintf(expected, sizeof expected, vital[i], index);
		if(strcmp(expected, topic) == 0){
			*pos = i;
			return 1;
		}
	}
	snprintf(expected, sizeof expected, alarm_fmt, index);
	if(strcmp(expected, topic) == 0){
		*alarm = 1;
		return 1;
	}
	return 0;
}

static void envelope_log(const char *kind, const char *id, const char *topic, const char *why)
{
	char line[640];
	snprintf(line, sizeof line, "ENVELOPE %s id=%s topic=%s why=%s",
			kind, id ? id : "", topic ? topic : "", why);
	note(line);
}

static void envelope_clear_anchors(struct session *slot)
{
	int i;
	for(i = 0; i < 3; i++){
		slot->env_anchor_set[i] = 0;
		slot->env_anchor_n[i] = 0;
	}
}

static double envelope_alarm_rate(const struct envelope_profile *profile)
{
	return profile->episode_n / (24.0 * 3600.0) + 1.0 / profile->isolated_mean;
}

static void envelope_prepare(struct session *slot, const struct envelope_profile *profile)
{
	if(slot->env_init){
		return;
	}
	slot->env_init = 1;
	slot->env_alarm_tokens = 2.0 * profile->episode_n;
}

static void envelope_alarm(struct session *slot, const struct envelope_profile *profile, const char *topic, double now)
{
	double burst = 2.0 * profile->episode_n;
	double rate = envelope_alarm_rate(profile);
	double tokens;
	if(slot->env_catchup){
		return;
	}
	tokens = slot->env_alarm_tokens;
	if(slot->env_have_alarm){
		tokens += (now - slot->env_last_alarm) * rate;
		if(tokens > burst){
			tokens = burst;
		}
	}
	slot->env_have_alarm = 1;
	slot->env_last_alarm = now;
	if(tokens < 1.0){
		slot->env_alarm_tokens = tokens;
		envelope_log("flag", slot->id, topic, "alarm");
		return;
	}
	slot->env_alarm_tokens = tokens - 1.0;
}

static void envelope_evidence(struct session *slot, double now)
{
	int i;
	int n;
	double kept[8];
	char line[160];
	if(!slot || is_suspect(slot->id)){
		return;
	}
	n = 0;
	for(i = 0; i < slot->env_ev_n && i < 8; i++){
		if(now - slot->env_ev_t[i] <= 600.0 && now - slot->env_ev_t[i] >= 0.0){
			kept[n++] = slot->env_ev_t[i];
		}
	}
	if(n < 8){
		kept[n++] = now;
	}
	slot->env_ev_n = n;
	for(i = 0; i < n; i++){
		slot->env_ev_t[i] = kept[i];
	}
	snprintf(line, sizeof line, "ENVELOPE evidence id=%s n=%d", slot->id, n);
	note(line);
	if(n < 3){
		return;
	}
	mark_suspect(slot->id);
	snprintf(line, sizeof line, "ESCALATE id=%s n=3", slot->id);
	note(line);
	restrict_one(slot->id);
	if(slot->announced){
		presence(slot->id);
	}
	kick_live(slot->id);
}

static void envelope_observe(struct session *slot, const char *topic, int qos, double now)
{
	const struct envelope_profile *profile;
	int index;
	int pos;
	int alarm;
	int evidence;
	int prospective;
	double elapsed;
	double gap;
	if(!slot || !topic){
		return;
	}
	profile = envelope_profile_for(slot->id);
	if(!profile || !envelope_index(slot->id, profile->prefix, &index)){
		return;
	}
	if(!envelope_topic(profile, index, topic, &pos, &alarm)){
		envelope_log("flag", slot->id, topic, "unknown-topic");
		envelope_evidence(slot, now);
		return;
	}
	envelope_prepare(slot, profile);
	evidence = 0;
	/* One notice when the floor goes quiet. The publish below clears it.
	 * A silence notice is not evidence and does not mark the identity. */
	if(slot->env_have_floor && !slot->env_silence && now - slot->env_last_floor > profile->gap_hi){
		slot->env_silence = 1;
		envelope_log("notice", slot->id, topic, "telemetry-missing");
	}
	slot->env_have_floor = 1;
	slot->env_last_floor = now;
	slot->env_silence = 0;
	if(qos != profile->qos){
		envelope_log("flag", slot->id, topic, "qos");
		evidence = 1;
	}
	/* Budget counts cycles, which start on the first topic. The cycle
	 * that crosses the budget is scored, not exempt. */
	if(slot->env_catchup && pos == 0){
		slot->env_catchup_used++;
		if(slot->env_catchup_used > slot->env_catchup_budget){
			slot->env_catchup = 0;
			envelope_log("notice", slot->id, topic, "catchup-end");
		}
	}
	if(alarm){
		envelope_alarm(slot, profile, topic, now);
		if(evidence){
			envelope_evidence(slot, now);
		}
		return;
	}
	if(slot->env_span){
		slot->env_span = 0;
		slot->env_catchup = 1;
		envelope_clear_anchors(slot);
		slot->env_expect = (pos + 1) % 3;
		if(pos == 0){
			slot->env_have_first = 1;
			slot->env_last_first = now;
		}else{
			slot->env_have_first = 0;
		}
		if(evidence){
			envelope_evidence(slot, now);
		}
		return;
	}
	if(pos != slot->env_expect){
		envelope_log("flag", slot->id, topic, "order");
		evidence = 1;
	}
	slot->env_expect = (pos + 1) % 3;
	if(pos == 0 && slot->env_have_first){
		gap = now - slot->env_last_first;
		if(slot->env_catchup && gap >= profile->gap_lo && gap <= profile->gap_hi){
			slot->env_catchup = 0;
		}else if(!slot->env_catchup && (gap < profile->gap_lo || gap > profile->gap_hi)){
			envelope_log("flag", slot->id, topic, gap < profile->gap_lo ? "gap-below" : "gap-above");
			evidence = 1;
		}
	}
	if(pos == 0){
		slot->env_have_first = 1;
		slot->env_last_first = now;
	}
	if(slot->env_catchup){
		if(evidence){
			envelope_evidence(slot, now);
		}
		return;
	}
	if(!slot->env_anchor_set[pos]){
		slot->env_anchor_set[pos] = 1;
		slot->env_anchor_t[pos] = now;
		slot->env_anchor_n[pos] = 1;
		if(evidence){
			envelope_evidence(slot, now);
		}
		return;
	}
	prospective = slot->env_anchor_n[pos] + 1;
	elapsed = now - slot->env_anchor_t[pos];
	if(elapsed >= 0.0 && profile->interval > 0.0
			&& prospective <= (int)(elapsed / profile->interval) + CYCLE_SLACK){
		slot->env_anchor_n[pos] = prospective;
	}else{
		envelope_log("flag", slot->id, topic, "cycle");
		evidence = 1;
	}
	if(evidence){
		envelope_evidence(slot, now);
	}
}

static void envelope_silence_tick(double now)
{
	int i;
	for(i = 0; i < MAX_SESSIONS; i++){
		struct session *slot = &sessions[i];
		const struct envelope_profile *profile;
		if(!slot->used || !slot->env_have_floor || slot->env_silence){
			continue;
		}
		profile = envelope_profile_for(slot->id);
		if(!profile){
			continue;
		}
		if(now - slot->env_last_floor > profile->gap_hi){
			slot->env_silence = 1;
			/* A notice only. Do not call mark_suspect. */
			envelope_log("notice", slot->id, "", "telemetry-missing");
		}
	}
}

static int on_acl(int event, void *event_data, void *userdata)
{
	struct mosquitto_evt_acl_check *ed = event_data;
	const char *id;
	struct session *slot;
	int deny = 0;
	const char *why = NULL;
	char line[640];
	int time_floor = 0;
	uint64_t t0 = 0;
	uint64_t rules_dt = 0;
	(void)event;
	(void)userdata;
	id = mosquitto_client_id(ed->client);
	time_floor = ed->access == MOSQ_ACL_WRITE && ed->topic && is_floor(ed->topic) && is_device(id);
	if(time_floor){
		t0 = nowns();
	}
	if(ed->access == MOSQ_ACL_WRITE && ed->topic && strncmp(ed->topic, "admin/", 6) == 0 && !is_admin(id)){
		deny = 1;
		why = "admin";
	}
	slot = find_session(id);
	if(!deny && slot && ed->access == MOSQ_ACL_WRITE && floor_or_command(ed->topic)){
		if(ed->client != slot->current){
			deny = 1;
			why = "other-context";
		}else if(slot->disconnected){
			deny = 1;
			why = "disconnected";
		}
	}
	if(!deny && slot && ed->access == MOSQ_ACL_WRITE && ed->topic && is_floor(ed->topic)){
		uint64_t rules_t0 = nowns();
		envelope_observe(slot, ed->topic, ed->qos, mono_now());
		rules_dt = nowns() - rules_t0;
	}
	if(!deny && ed->access == MOSQ_ACL_READ && is_command(ed->topic)){
		struct rec *rec = find_rec(ed->payload);
		unsigned char digest[CC_SHA256_DIGEST_LENGTH];
		if(is_suspect(id)){
			deny = 1;
			why = "receiver";
		}else if(rec && ed->payload){
			CC_SHA256(ed->payload, ed->payloadlen, digest);
			if(memcmp(digest, rec->hash, sizeof digest) == 0 && is_suspect(rec->source)){
				deny = 1;
				why = "source";
			}
		}
	}
	if(why){
		snprintf(line, sizeof line, "ACL %s id=%s topic=%s why=%s",
				deny ? "DENY" : "allow", id ? id : "", ed->topic ? ed->topic : "", why);
		note(line);
	}
	/* A denied publish, subscribe or will is one evidence event.
	 * A denied command read is the restriction itself, not new evidence. */
	if(deny && slot && is_device(id)
			&& (ed->access == MOSQ_ACL_WRITE || ed->access == MOSQ_ACL_SUBSCRIBE)){
		envelope_evidence(slot, mono_now());
	}
	if(time_floor && !deny){
		lat_acl_ns = nowns() - t0;
		lat_rules_ns = rules_dt;
		lat_pending = 1;
	}
	return deny ? MOSQ_ERR_ACL_DENIED : MOSQ_ERR_SUCCESS;
}

static int on_message(int event, void *event_data, void *userdata)
{
	struct mosquitto_evt_message *ed = event_data;
	const char *id;
	mosquitto_property *fresh = NULL;
	char line[512];
	int rc;
	int time_floor;
	uint64_t t0;
	(void)event;
	(void)userdata;
	id = mosquitto_client_id(ed->client);
	time_floor = ed->topic && is_floor(ed->topic) && is_device(id);
	t0 = time_floor ? nowns() : 0;
	if(ed->topic && strcmp(ed->topic, "admin/restrict") == 0 && is_admin(id)
			&& ed->payload && ed->payloadlen > 0 && ed->payloadlen < 64){
		char who[64];
		memcpy(who, ed->payload, ed->payloadlen);
		who[ed->payloadlen] = '\0';
		mark_suspect(who);
		snprintf(line, sizeof line, "RESTRICT id=%s by=%s", who, id);
		note(line);
		restrict_one(who);
		{
			struct session *who_slot = find_session(who);
			if(who_slot && who_slot->announced){
				presence(who);
			}
		}
		kick_live(who);
		return MOSQ_ERR_SUCCESS;
	}
	if(ed->topic && strcmp(ed->topic, "admin/clear") == 0 && is_admin(id)
			&& ed->payload && ed->payloadlen > 0 && ed->payloadlen < 64){
		char who[64];
		memcpy(who, ed->payload, ed->payloadlen);
		who[ed->payloadlen] = '\0';
		clear_suspect(who);
		snprintf(line, sizeof line, "CLEAR id=%s by=%s", who, id);
		note(line);
		return MOSQ_ERR_SUCCESS;
	}
	if(ed->topic && strcmp(ed->topic, "admin/kick") == 0 && is_admin(id)
			&& ed->payload && ed->payloadlen > 0 && ed->payloadlen < 64){
		char who[64];
		int kick_rc;
		memcpy(who, ed->payload, ed->payloadlen);
		who[ed->payloadlen] = '\0';
		kick_rc = mosquitto_kick_client_by_clientid(who, false);
		snprintf(line, sizeof line, "KICK id=%s rc=%d", who, kick_rc);
		note(line);
		return MOSQ_ERR_SUCCESS;
	}
	if(id && ed->payload){
		remember(id, ed->payload, ed->payload, ed->payloadlen);
	}
	if(ed->retain && ed->topic && id && floor_or_command(ed->topic)){
		remember_retained(id, ed->topic, ed->payload, ed->payloadlen, ed->qos);
	}
	rc = mosquitto_property_add_string_pair(&fresh, MQTT_PROP_USER_PROPERTY, "trust", "broker");
	if(rc != MOSQ_ERR_SUCCESS){
		return rc;
	}
	rc = mosquitto_property_add_string_pair(&fresh, MQTT_PROP_USER_PROPERTY, "source", id ? id : "");
	if(rc != MOSQ_ERR_SUCCESS){
		return rc;
	}
	ed->properties = fresh;
	if(time_floor && lat_pending && lat_n < LAT_CAP){
		lat_total[lat_n] = lat_acl_ns + (nowns() - t0);
		lat_rules[lat_n] = lat_rules_ns;
		lat_n++;
	}
	lat_pending = 0;
	return MOSQ_ERR_SUCCESS;
}

static int on_disconnect(int event, void *event_data, void *userdata)
{
	struct mosquitto_evt_disconnect *ed = event_data;
	const char *id;
	struct session *slot;
	char line[320];
	(void)event;
	(void)userdata;
	id = mosquitto_client_id(ed->client);
	slot = find_session(id);
	if(slot && slot->current == ed->client){
		slot->disconnected = 1;
		slot->env_disc_mono = mono_now();
		snprintf(line, sizeof line, "MARK-DISCONNECTED id=%s", id ? id : "");
		note(line);
		presence(id);
	}
	return MOSQ_ERR_SUCCESS;
}

static int catchup_budget(double outage, double interval)
{
	int whole;
	if(interval <= 0.0 || outage <= 0.0){
		return 1;
	}
	whole = (int)(outage / interval);
	if((double)whole * interval < outage){
		whole++;
	}
	return whole + 1;
}

static void note_reconnect(struct session *slot, double now)
{
	int i;
	int n;
	double kept[8];
	const struct envelope_profile *profile;
	if(!slot){
		return;
	}
	profile = envelope_profile_for(slot->id);
	if(!profile){
		return;
	}
	n = 0;
	for(i = 0; i < slot->env_re_n && i < 8; i++){
		if(now - slot->env_re_t[i] <= 600.0 && now - slot->env_re_t[i] >= 0.0){
			kept[n++] = slot->env_re_t[i];
		}
	}
	if(n < 8){
		kept[n++] = now;
	}
	slot->env_re_n = n;
	for(i = 0; i < n; i++){
		slot->env_re_t[i] = kept[i];
	}
	/* The first reconnect in the window is a stall. Each later one is
	 * one evidence event, so a new free cycle cannot be refreshed forever. */
	if(n > 1){
		envelope_log("flag", slot->id, "", "reconnect");
		envelope_evidence(slot, now);
	}
}

static int on_auth(int event, void *event_data, void *userdata)
{
	struct mosquitto_evt_basic_auth *ed = event_data;
	const char *id;
	struct session *slot;
	char line[320];
	(void)event;
	(void)userdata;
	if(!ed->username || !ed->password || !password_ok(ed->username, ed->password)){
		snprintf(line, sizeof line, "AUTH fail user=%s", ed->username ? ed->username : "-");
		note(line);
		return MOSQ_ERR_AUTH;
	}
	id = mosquitto_client_id(ed->client);
	if(!id || strcmp(id, ed->username) != 0){
		snprintf(line, sizeof line, "AUTH unbound user=%s id=%s", ed->username, id ? id : "-");
		note(line);
		return MOSQ_ERR_AUTH;
	}
	slot = upsert_session(id);
	if(!slot){
		return MOSQ_ERR_AUTH;
	}
	slot->current = ed->client;
	if(slot->disconnected){
		const struct envelope_profile *profile = envelope_profile_for(id);
		double now = mono_now();
		double outage = 0.0;
		if(slot->env_disc_mono > 0.0 && now >= slot->env_disc_mono){
			outage = now - slot->env_disc_mono;
		}
		slot->env_catchup = 1;
		slot->env_span = 1;
		slot->env_catchup_used = 0;
		slot->env_catchup_budget = catchup_budget(outage, profile ? profile->interval : 0.0);
		snprintf(line, sizeof line, "CATCHUP id=%s outage_s=%.3f budget=%d",
				id, outage, slot->env_catchup_budget);
		note(line);
		note_reconnect(slot, now);
	}
	slot->disconnected = 0;
	snprintf(line, sizeof line, "AUTH id=%s ptr=%p", id, (void *)ed->client);
	note(line);
	return MOSQ_ERR_SUCCESS;
}

static int on_tick(int event, void *event_data, void *userdata)
{
	(void)event;
	(void)event_data;
	(void)userdata;
	evict_records();
	envelope_silence_tick(mono_now());
	return MOSQ_ERR_SUCCESS;
}

int mosquitto_plugin_version(int supported_version_count, const int *supported_versions)
{
	int i;
	for(i = 0; i < supported_version_count; i++){
		if(supported_versions[i] == 5){
			return 5;
		}
	}
	return -1;
}

int mosquitto_plugin_init(mosquitto_plugin_id_t *identifier, void **userdata, struct mosquitto_opt *options, int option_count)
{
	int i;
	int rc;
	const char *password_file = NULL;
	(void)userdata;
	pid = identifier;
	for(i = 0; i < option_count; i++){
		if(options[i].key && strcmp(options[i].key, "password_file") == 0){
			password_file = options[i].value;
		}else if(options[i].key && strcmp(options[i].key, "admin_prefix") == 0 && options[i].value){
			admin_prefix = options[i].value;
		}else if(options[i].key && strcmp(options[i].key, "no_kick") == 0){
			kick_on_restrict = 0;
			note("KICK on restrict disabled");
		}
	}
	if(password_file){
		load_passwords(password_file);
	}else{
		note("PASSWORD file not configured");
	}
	rc = mosquitto_callback_register(pid, MOSQ_EVT_ACL_CHECK, on_acl, NULL, NULL);
	if(rc != MOSQ_ERR_SUCCESS) return rc;
	rc = mosquitto_callback_register(pid, MOSQ_EVT_MESSAGE, on_message, NULL, NULL);
	if(rc != MOSQ_ERR_SUCCESS) return rc;
	rc = mosquitto_callback_register(pid, MOSQ_EVT_DISCONNECT, on_disconnect, NULL, NULL);
	if(rc != MOSQ_ERR_SUCCESS) return rc;
	rc = mosquitto_callback_register(pid, MOSQ_EVT_BASIC_AUTH, on_auth, NULL, NULL);
	if(rc != MOSQ_ERR_SUCCESS) return rc;
	return mosquitto_callback_register(pid, MOSQ_EVT_TICK, on_tick, NULL, NULL);
}

int mosquitto_plugin_cleanup(void *userdata, struct mosquitto_opt *options, int option_count)
{
	(void)userdata;
	(void)options;
	(void)option_count;
	if(pid){
		mosquitto_callback_unregister(pid, MOSQ_EVT_ACL_CHECK, on_acl, NULL);
		mosquitto_callback_unregister(pid, MOSQ_EVT_MESSAGE, on_message, NULL);
		mosquitto_callback_unregister(pid, MOSQ_EVT_DISCONNECT, on_disconnect, NULL);
		mosquitto_callback_unregister(pid, MOSQ_EVT_BASIC_AUTH, on_auth, NULL);
		mosquitto_callback_unregister(pid, MOSQ_EVT_TICK, on_tick, NULL);
	}
	lat_dump();
	if(logf){
		fclose(logf);
		logf = NULL;
	}
	return 0;
}
