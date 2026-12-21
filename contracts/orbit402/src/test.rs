use super::*;
use soroban_sdk::{
    testutils::{Address as _, Ledger as _},
    token, Address, Env, String, Vec,
};

fn setup() -> (Env, Address, Address, Address, Address, Orbit402Client<'static>) {
    let env = Env::default();
    env.mock_all_auths();
    env.ledger().with_mut(|l| {
        l.sequence_number = 100;
        l.timestamp = 1_767_225_600; // 2026-01-01T00:00:00Z
    });

    let admin = Address::generate(&env);
    let owner = Address::generate(&env);
    let agent = Address::generate(&env);
    let provider = Address::generate(&env);

    // Native-style SAC token administered by `admin`.
    let token_id = env.register_stellar_asset_contract_v2(admin.clone());
    let token_addr = token_id.address();
    let token_admin = token::StellarAssetClient::new(&env, &token_addr);
    token_admin.mint(&agent, &1_000_000_000); // 100 XLM (7 decimals)

    let contract_id = env.register(Orbit402, ());
    let client = Orbit402Client::new(&env, &contract_id);
    client.init(&admin);

    (env, owner, agent, provider, token_addr, client)
}

fn register_forecast(env: &Env, client: &Orbit402Client, provider: &Address, token: &Address) {
    client.register_service(
        provider,
        &Symbol::new(env, "forecast"),
        &500_000, // 0.05 XLM per call
        token,
        &Vec::new(env),
    );
}

#[test]
fn pay_happy_path_settles_and_records_receipt() {
    let (env, owner, agent, provider, token_addr, client) = setup();
    register_forecast(&env, &client, &provider, &token_addr);
    client.delegate(&owner, &agent, &5_000_000, &1_000_000, &10_000);

    let receipt_id = client.pay(&agent, &Symbol::new(&env, "forecast"), &42);
    assert_eq!(receipt_id, 1);

    let token_client = token::Client::new(&env, &token_addr);
    assert_eq!(token_client.balance(&provider), 500_000);
    assert_eq!(client.spent_today(&agent), 500_000);

    let receipt = client.get_receipt(&1);
    assert_eq!(receipt.amount, 500_000);
    assert_eq!(receipt.nonce, 42);

    let svc = client.get_service(&Symbol::new(&env, "forecast"));
    assert_eq!(svc.total_calls, 1);
    assert_eq!(svc.total_earned, 500_000);
}

#[test]
fn pay_rejects_replayed_nonce() {
    let (env, owner, agent, provider, token_addr, client) = setup();
    register_forecast(&env, &client, &provider, &token_addr);
    client.delegate(&owner, &agent, &5_000_000, &1_000_000, &10_000);

    client.pay(&agent, &Symbol::new(&env, "forecast"), &7);
    let err = client.try_pay(&agent, &Symbol::new(&env, "forecast"), &7);
    assert_eq!(err, Err(Ok(Error::NonceAlreadyUsed)));
}

#[test]
fn pay_enforces_per_call_and_daily_caps() {
    let (env, owner, agent, provider, token_addr, client) = setup();
    register_forecast(&env, &client, &provider, &token_addr);
    // Per-call cap below the 500_000 price.
    client.delegate(&owner, &agent, &5_000_000, &100_000, &10_000);
    let err = client.try_pay(&agent, &Symbol::new(&env, "forecast"), &1);
    assert_eq!(err, Err(Ok(Error::PerCallCapExceeded)));

    // Daily cap allows exactly one call.
    client.delegate(&owner, &agent, &500_000, &500_000, &10_000);
    client.pay(&agent, &Symbol::new(&env, "forecast"), &2);
    let err = client.try_pay(&agent, &Symbol::new(&env, "forecast"), &3);
    assert_eq!(err, Err(Ok(Error::DailyCapExceeded)));
}

#[test]
fn pay_rejects_expired_and_revoked_delegation() {
    let (env, owner, agent, provider, token_addr, client) = setup();
    register_forecast(&env, &client, &provider, &token_addr);
    client.delegate(&owner, &agent, &5_000_000, &1_000_000, &200);

    env.ledger().with_mut(|l| l.sequence_number = 201);
    let err = client.try_pay(&agent, &Symbol::new(&env, "forecast"), &1);
    assert_eq!(err, Err(Ok(Error::DelegationExpired)));

    env.ledger().with_mut(|l| l.sequence_number = 150);
    client.revoke(&owner, &agent);
    let err = client.try_pay(&agent, &Symbol::new(&env, "forecast"), &2);
    assert_eq!(err, Err(Ok(Error::DelegationInactive)));
}

#[test]
fn pay_settles_revenue_split_atomically() {
    let (env, owner, agent, provider, token_addr, client) = setup();
    let platform = Address::generate(&env);
    let mut splits: Vec<(Address, u32)> = Vec::new(&env);
    splits.push_back((provider.clone(), 9_000)); // 90%
    splits.push_back((platform.clone(), 1_000)); // 10%
    client.register_service(
        &provider,
        &Symbol::new(&env, "forecast"),
        &1_000_000,
        &token_addr,
        &splits,
    );
    client.delegate(&owner, &agent, &5_000_000, &1_000_000, &10_000);

    client.pay(&agent, &Symbol::new(&env, "forecast"), &99);

    let token_client = token::Client::new(&env, &token_addr);
    assert_eq!(token_client.balance(&provider), 900_000);
    assert_eq!(token_client.balance(&platform), 100_000);
}

#[test]
fn register_rejects_invalid_split() {
    let (env, _owner, _agent, provider, token_addr, client) = setup();
    let mut splits: Vec<(Address, u32)> = Vec::new(&env);
    splits.push_back((provider.clone(), 5_000)); // sums to 5000, not 10000
    let err = client.try_register_service(
        &provider,
        &Symbol::new(&env, "forecast"),
        &500_000,
        &token_addr,
        &splits,
    );
    assert_eq!(err, Err(Ok(Error::InvalidSplit)));
}

#[test]
fn pay_without_delegation_fails() {
    let (env, _owner, agent, provider, token_addr, client) = setup();
    register_forecast(&env, &client, &provider, &token_addr);
    let err = client.try_pay(&agent, &Symbol::new(&env, "forecast"), &1);
    assert_eq!(err, Err(Ok(Error::NoDelegation)));
    // Silence unused-import warnings for String in some SDK versions.
    let _ = String::from_str(&env, "orbit402");
}
