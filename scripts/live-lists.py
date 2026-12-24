"""Write live/lists programs: one read-only call per service, for a check against AWS.

    python3 scripts/live-lists.py <eider-aws checkout> <output dir> [reads]

For each generated module it takes the shortest list_* operation whose input has no required
member; Cost Explorer is left out because its requests are billed. It writes batchNN.ei (25
services each; copy them into the checkout to build them) and listNN, the services in that
batch. Run one service per process, with AWS_PROFILE and AWS_REGION set: `./batchNN sqs`
prints `sqs list_queues OK`, or `ERR` and the error.

With `reads` it writes the calls of READS instead: services without such a list operation, and
one of their other reads. Arguments that name a resource name one that doesn't exist, so the
answer is a service error; ACCOUNT is replaced by $AWS_ACCOUNT_ID when the program runs.
Not in READS: services that only have writes (or reads that are billed).
"""
import re,glob,os,sys
root,out=sys.argv[1],sys.argv[2]
os.makedirs(out,exist_ok=True)
skip={'costexplorer'}
N='eider-aws-test-none'
U='00000000-0000-4000-8000-000000000000'
def arn(svc,rest): return f'arn:aws:{svc}:us-east-1:ACCOUNT:{rest}'
READS={
    'accountaccessruntime':('list_roles',N), 'agentdiscovery':('search_public_records',),
    'agentregistry':('batch_get_discoverable_registry_record',), 'amplifyuibuilder':('list_codegen_jobs',N,'staging'),
    'apigateway':('get_rest_apis',), 'apigatewaymanagementapi':None,
    'appconfigcloudextension':None, 'appconfigdata':('get_latest_configuration',N),
    'applicationautoscaling':('describe_scalable_targets','dynamodb'),
    'applicationdiscoveryservice':('describe_agents',), 'autoscaling':('describe_auto_scaling_groups',),
    'autoscalingplans':('describe_scaling_plans',),
    'bedrockdataautomationruntime':('get_data_automation_status',arn('bedrock','data-automation-invocation/'+U)),
    'braket':('search_devices',), 'budgets':('describe_budgets','ACCOUNT'),
    'chimesdkmeetings':('get_meeting',U), 'chimesdkmessaging':('get_messaging_session_endpoint',),
    'cloudfrontkeyvaluestore':('describe_key_value_store','arn:aws:cloudfront::ACCOUNT:key-value-store/'+U),
    'cloudhsmv2':('describe_clusters',), 'cloudsearch':('describe_domains',),
    'cognitoidentity':('describe_identity_pool','us-east-1:'+U),
    'cognitoidentityprovider':('describe_user_pool','us-east-1_eiderNone'),
    'computeoptimizer':('get_enrollment_status',),
    'connectcontactlens':('list_realtime_contact_analysis_segments',U,U),
    'connectparticipant':('get_transcript',N), 'connectscheduling':('get_time_off',U,U,U),
    'costandusagereportservice':('describe_report_definitions',),
    'credentialbroker':('get_api_key',arn('credentialbroker','provider/'+N)), 'dax':('describe_clusters',),
    'directoryservicedata':('list_users','d-0000000000'), 'dlm':('get_lifecycle_policies',),
    'docdb':('describe_db_clusters',), 'ebs':('list_snapshot_blocks','snap-00000000000000000'),
    'efs':('describe_file_systems',), 'elasticloadbalancing':('describe_load_balancers',),
    'elasticloadbalancingv2':('describe_load_balancers',),
    'forecastquery':('query_forecast',arn('forecast','forecast/'+N)), 'fsx':('describe_file_systems',),
    'geomaps':('get_style_descriptor','Standard'), 'geoplaces':None, 'glacier':('list_vaults','-'),
    'health':('describe_events',), 'iamtoolbox':('get_request_authorization_details',N),
    'iotjobsdataplane':('get_pending_job_executions',N), 'iotthingsgraph':('search_system_templates',),
    'kinesisvideosignaling':('get_ice_server_config',arn('kinesisvideo','channel/'+N+'/1234567890123')),
    'lexmodelbuildingservice':('get_bots',), 'lexruntimeservice':('get_session',N,'test','none'),
    'lexruntimev2':('get_session','AAAAAAAAAA','TSTALIASID','en_US','none'),
    'lightsail':('get_bundles',), 'machinelearning':('describe_ml_models',),
    'managedblockchainquery':('batch_get_token_balance',), 'marketplacecatalog':('list_change_sets','AWSMarketplace'),
    'marketplacedeployment':('list_tags_for_resource',arn('aws-marketplace','AWSMarketplace/DeploymentParameter/'+N)),
    'marketplaceentitlementservice':('get_entitlements',N), 'memorydb':('describe_clusters',),
    'migrationhubconfig':('get_home_region',), 'neptune':('describe_db_clusters',),
    'partnercentralaccount':('get_connection_preferences','AWS'),
    'partnercentralanalytics':('list_data_subscriptions','AWS'), 'partnercentralbenefits':('list_benefits','AWS'),
    'partnercentralchannel':('list_relationships','AWS'), 'partnercentralmarketing':('list_campaigns','AWS'),
    'partnercentralrevenuemeasurement':('list_revenue_attributions','AWS'),
    'partnercentralselling':('get_selling_system_settings','AWS'),
    'personalizeruntime':('get_recommendations',), 'pi':('list_available_resource_metrics','RDS','db-EIDERNONE'),
    'pricing':('describe_services',), 'qapps':('list_q_apps',U), 'rbin':('list_rules','EBS_SNAPSHOT'),
    'rds':('describe_db_instances',), 's3control':('get_public_access_block','ACCOUNT'),
    'sagemakera2iruntime':('describe_human_loop',N), 'sagemakeredge':('get_deployments',N,N),
    'sagemakerfeaturestoreruntime':('batch_get_record',), 'sagemakermetrics':('batch_get_metrics',),
    'sagemakertrainingsessionruntime':('get_training_operation_result',N,U),
    'savingsplans':('describe_savings_plans',), 'sso':('list_accounts',N), 'sts':('get_caller_identity',),
    'support':('describe_services',), 'swf':('list_domains','REGISTERED'), 'wafv2':('get_web_acl',),
    'workdocs':('describe_users',), 'workmailmessageflow':('get_raw_message_content',U),
}
reads=sys.argv[3:]==['reads']
picks=[];none=[]
hdr=re.compile(r'; \d+ operations\)')
for f in sorted(glob.glob(root+'/*.ei')):
    m=os.path.basename(f)[:-3]; t=open(f).read()
    if not hdr.search(t[:600]) or m in skip: continue
    if reads:
        if READS.get(m):
            n,*args=READS[m]; ty=re.search(rf'^pub fn {n}\(c: Client, input: (\w+)\)',t,re.M)[1]
            z=re.search(rf'^pub fn (new_\w+)\([^)]*\) -> {ty} ',t,re.M)[1]
            picks.append((m,n,z+'('+', '.join(f'arg("{a}")' for a in args)+')'))
        continue
    zero=dict(re.findall(r'^pub fn (new_\w+)\(\) -> (\w+) ',t,re.M))
    bytype={v:k for k,v in zero.items()}
    c=[(n,ty) for n,ty in re.findall(r'^pub fn (list_\w+)\(c: Client, input: (\w+)\)',t,re.M) if not n.endswith('_pages') and ty in bytype]
    if not c: none.append(m); continue
    n,ty=min(c,key=lambda x:(len(x[0]),x[0]))
    picks.append((m,n,bytype[ty]+'()'))
B=25
for b in range(0,len(picks),B):
    grp=picks[b:b+B]; k=b//B
    s=['import core.sys','import std.bytes','import std.env','import aws.client']+[f'import aws.{m}' for m,_,_ in grp]+['']
    if reads:
        s[1:1]=['import std.strings']
        s+=['fn arg(s: str) -> String uses io {',
            '    let id = String.from_bytes(env.get("AWS_ACCOUNT_ID".bytes()).unwrap_or(List.new())).unwrap_or(String.from(""))',
            '    strings.replace(s, "ACCOUNT", id)','}','']
    for m,n,z in grp:
        s+=[f'fn call_{m}() uses net, io, clock, threads, fs {{',
            '    let cfg = match client.load() {',
            '        Ok(c) => c',
            '        Err(e) => { print("config: {e}"); return }',
            '    }',
            f'    let c = match {m}.new(cfg) {{',
            f'        Ok(c) => c',
            f'        Err(e) => {{ print("{m} {n} NEW {{e}}"); return }}',
            f'    }}',
            f'    match {m}.{n}(c, {m}.{z}) {{',
            f'        Ok(_) => print("{m} {n} OK"),',
            f'        Err(e) => {{',
            f'            let t = client.error_text(e)',
            f'            print("{m} {n} ERR {{t}}")',
            f'        }}',
            f'    }}',
            f'}}','']
    s+=['fn main() uses net, io, clock, threads, fs {','    for x in env.args() {']+[f'        if bytes.eq(x.copy(), sys.lit("{m}")) {{ call_{m}() }}' for m,_,_ in grp]+['    }','}','']
    open(f'{out}/list{k:02d}','w').write('\n'.join(m for m,_,_ in grp)+'\n')
    open(f'{out}/batch{k:02d}.ei','w').write('\n'.join(s))
print(len(picks),'picked;',len(none),'without a no-argument list operation:',' '.join(none))
