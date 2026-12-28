package io.github.andyhorbach.txnqa.transaction;

import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;
import java.util.UUID;

/**
 * Implements contract section 5. The claim record is written in its own
 * transaction (REQUIRES_NEW) so concurrent duplicates observe it immediately,
 * before the business transaction commits (D-6, R-09).
 *
 * On successful creation, the original HTTP response fields are stored as an
 * immutable JSONB snapshot. Replays use that snapshot even after the underlying
 * transaction advances; legacy rows without a snapshot retain current-state
 * replay because their original response cannot be reconstructed (D-8).
 */
@Service
public class IdempotencyService {

    public enum Outcome {NEW, REPLAY, IN_FLIGHT, PAYLOAD_MISMATCH}

    public record BeginResult(Outcome outcome, UUID transactionId, TransactionResponse responseSnapshot) {
    }

    private final JdbcClient jdbc;

    public IdempotencyService(JdbcClient jdbc) {
        this.jdbc = jdbc;
    }

    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public BeginResult begin(UUID userId, String key, String requestHash) {
        int inserted = jdbc.sql("""
                        INSERT INTO idempotency_record (user_id, idempotency_key, request_hash, in_flight)
                        VALUES (:userId, :key, :hash, true)
                        ON CONFLICT DO NOTHING
                        """)
                .param("userId", userId)
                .param("key", key)
                .param("hash", requestHash)
                .update();
        if (inserted == 1) {
            return new BeginResult(Outcome.NEW, null, null);
        }
        return jdbc.sql("""
                        SELECT request_hash, in_flight, transaction_id,
                               response_snapshot ->> 'id' AS snapshot_id,
                               response_snapshot ->> 'accountId' AS snapshot_account_id,
                               response_snapshot ->> 'type' AS snapshot_type,
                               response_snapshot ->> 'amount' AS snapshot_amount,
                               response_snapshot ->> 'currency' AS snapshot_currency,
                               response_snapshot ->> 'status' AS snapshot_status,
                               response_snapshot ->> 'originalTransactionId' AS snapshot_original_transaction_id,
                               response_snapshot ->> 'createdAt' AS snapshot_created_at
                        FROM idempotency_record
                        WHERE user_id = :userId AND idempotency_key = :key
                        """)
                .param("userId", userId)
                .param("key", key)
                .query((rs, rowNum) -> {
                    if (!requestHash.equals(rs.getString("request_hash"))) {
                        return new BeginResult(Outcome.PAYLOAD_MISMATCH, null, null);
                    }
                    if (rs.getBoolean("in_flight")) {
                        return new BeginResult(Outcome.IN_FLIGHT, null, null);
                    }
                    String snapshotId = rs.getString("snapshot_id");
                    TransactionResponse snapshot = snapshotId == null ? null : new TransactionResponse(
                            snapshotId,
                            rs.getString("snapshot_account_id"),
                            rs.getString("snapshot_type"),
                            rs.getString("snapshot_amount"),
                            rs.getString("snapshot_currency"),
                            rs.getString("snapshot_status"),
                            rs.getString("snapshot_original_transaction_id"),
                            rs.getString("snapshot_created_at"));
                    return new BeginResult(
                            Outcome.REPLAY,
                            rs.getObject("transaction_id", UUID.class),
                            snapshot);
                })
                .single();
    }

    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public void complete(UUID userId, String key, UUID transactionId, TransactionResponse snapshot) {
        int updated = jdbc.sql("""
                        UPDATE idempotency_record
                        SET in_flight = false,
                            transaction_id = :transactionId,
                            response_snapshot = jsonb_build_object(
                                'id', CAST(:snapshotId AS TEXT),
                                'accountId', CAST(:snapshotAccountId AS TEXT),
                                'type', CAST(:snapshotType AS TEXT),
                                'amount', CAST(:snapshotAmount AS TEXT),
                                'currency', CAST(:snapshotCurrency AS TEXT),
                                'status', CAST(:snapshotStatus AS TEXT),
                                'originalTransactionId', CAST(:snapshotOriginalTransactionId AS TEXT),
                                'createdAt', CAST(:snapshotCreatedAt AS TEXT)
                            )
                        WHERE user_id = :userId AND idempotency_key = :key
                        """)
                .param("userId", userId)
                .param("key", key)
                .param("transactionId", transactionId)
                .param("snapshotId", snapshot.id())
                .param("snapshotAccountId", snapshot.accountId())
                .param("snapshotType", snapshot.type())
                .param("snapshotAmount", snapshot.amount())
                .param("snapshotCurrency", snapshot.currency())
                .param("snapshotStatus", snapshot.status())
                .param("snapshotOriginalTransactionId", snapshot.originalTransactionId())
                .param("snapshotCreatedAt", snapshot.createdAt())
                .update();
        if (updated != 1) {
            throw new IllegalStateException("Idempotency claim was not available to store the response snapshot");
        }
    }

    /**
     * A rejected request releases its key so the client may retry with the
     * same key after correcting the cause; only successful creation binds a key.
     */
    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public void release(UUID userId, String key) {
        jdbc.sql("DELETE FROM idempotency_record WHERE user_id = :userId AND idempotency_key = :key")
                .param("userId", userId)
                .param("key", key)
                .update();
    }

    public static String requestHash(UUID accountId, TransactionType type, String normalizedAmount,
                                     String currency, UUID originalTransactionId) {
        String canonical = accountId + "\n" + type + "\n" + normalizedAmount + "\n" + currency + "\n"
                + (originalTransactionId == null ? "" : originalTransactionId);
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            return HexFormat.of().formatHex(digest.digest(canonical.getBytes(StandardCharsets.UTF_8)));
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException("SHA-256 unavailable", e);
        }
    }
}
